"""Typed declaration document intake contracts and lineage helpers."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

DeclarationSourceType: TypeAlias = Literal[
    "invoice",
    "packing_list",
    "transport_document",
    "certificate",
    "supplier_declaration",
    "bom",
    "catalog_spreadsheet",
    "product_master",
    "other",
]


class DeclarationEvidenceLineage(BaseModel):
    """Immutable lineage metadata attached to an uploaded declaration file.

    Args:
        evidence_id: Stable evidence identifier derived from job, filename, and checksum.
        intake_job_id: Stable declaration intake job identifier.
        source_type: Declaration source type inferred or supplied for the file.
        checksum_sha256: SHA-256 checksum of the uploaded file bytes.
        upload_actor: Actor responsible for the upload.
        original_filename: Sanitized original filename.
        storage_uri: Storage pointer for the uploaded file.
        captured_at: UTC timestamp when lineage was created.

    Returns:
        A validated immutable lineage model.

    Raises:
        pydantic.ValidationError: If required lineage fields are invalid.
    """

    model_config = ConfigDict(frozen=True)

    evidence_id: str
    intake_job_id: str
    source_type: DeclarationSourceType
    checksum_sha256: str
    upload_actor: str
    original_filename: str
    upload_sequence: int | None = Field(default=None, ge=0)
    storage_uri: str | None = None
    captured_at: str


class DeclarationIntakeRecord(BaseModel):
    """Declaration document intake record for batch uploads.

    Args:
        evidence_id: Stable evidence identifier for the uploaded file.
        intake_job_id: Stable declaration intake job identifier.
        filename: Sanitized original filename.
        source_type: Declaration source type inferred or supplied for the file.
        upload_actor: Actor responsible for the upload.
        checksum_sha256: SHA-256 checksum of the uploaded file bytes.
        mime_type: Detected upload MIME type.
        size_bytes: File size in bytes.
        storage_uri: Storage pointer for the uploaded file.
        lineage: Immutable lineage metadata for audit and downstream extraction.

    Returns:
        A validated declaration intake record.

    Raises:
        pydantic.ValidationError: If required record fields are invalid.
    """

    model_config = ConfigDict(frozen=True)

    evidence_id: str
    intake_job_id: str
    filename: str
    source_type: DeclarationSourceType
    upload_actor: str
    checksum_sha256: str
    mime_type: str
    size_bytes: int = Field(ge=0)
    upload_sequence: int | None = Field(default=None, ge=0)
    storage_uri: str | None = None
    lineage: DeclarationEvidenceLineage

    def lineage_json(self) -> str:
        """Serialize immutable lineage for storage.

        Args:
            None.

        Returns:
            Compact JSON lineage payload.

        Raises:
            TypeError: If lineage contains non-serializable data.
        """

        return json.dumps(self.lineage.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def declaration_intake_job_id(session_id: str, nonce: str | None = None) -> str:
    """Return an intake job identifier for one declaration upload batch.

    Args:
        session_id: Current FastHTML session identifier.
        nonce: Optional deterministic nonce for tests or external correlation.

    Returns:
        Declaration intake job ID unique to the upload batch.
    """

    normalized = session_id.strip() or "legacy"
    unique_part = nonce or uuid.uuid4().hex
    digest = hashlib.sha256(f"{normalized}|{unique_part}".encode()).hexdigest()[:12]
    return f"decl-{digest}"


def declaration_upload_actor(session_id: str) -> str:
    """Return a non-secret actor label for session-originated uploads.

    Args:
        session_id: Current FastHTML session identifier.

    Returns:
        Opaque actor label suitable for reviewer UI and lineage storage.
    """

    normalized = session_id.strip() or "legacy"
    digest = hashlib.sha256(normalized.encode()).hexdigest()[:10]
    return f"session_actor:{digest}"


def declaration_storage_uri(
    *,
    intake_job_id: str,
    evidence_id: str,
    filename: str,
) -> str:
    """Build the immutable storage pointer for uploaded declaration evidence.

    Args:
        intake_job_id: Declaration intake job identifier.
        evidence_id: Immutable evidence identifier for the uploaded file.
        filename: Sanitized upload filename.

    Returns:
        SQLite storage URI that remains unique even for duplicate filenames.
    """

    safe_filename = Path(filename).name
    return f"sqlite://batch_files/{intake_job_id}/{evidence_id}/{safe_filename}"


def infer_declaration_source_type(
    filename: str,
    mime_type: str | None = None,
) -> DeclarationSourceType:
    """Infer the declaration source type from filename and MIME hints.

    Args:
        filename: Sanitized upload filename.
        mime_type: Detected MIME type, when available.

    Returns:
        Best-effort declaration source type.
    """

    name = Path(filename).name.lower()
    normalized = name.replace("-", "_").replace(" ", "_")
    if "supplier" in normalized and "declaration" in normalized:
        return "supplier_declaration"
    if "packing" in normalized or "packlist" in normalized:
        return "packing_list"
    if any(token in normalized for token in ("awb", "bill_of_lading", "bol", "cmr", "transport", "waybill")):
        return "transport_document"
    if "certificate" in normalized or normalized.startswith("cert_") or "_cert" in normalized:
        return "certificate"
    if "bom" in normalized or "bill_of_material" in normalized:
        return "bom"
    if "product_master" in normalized or "item_master" in normalized or "sku_master" in normalized:
        return "product_master"
    if "catalog" in normalized or "catalogue" in normalized:
        return "catalog_spreadsheet"
    if "invoice" in normalized or normalized.startswith("inv_"):
        return "invoice"
    if mime_type in {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "text/csv",
    }:
        return "catalog_spreadsheet"
    return "other"


def create_declaration_intake_record(
    *,
    filename: str,
    content: bytes,
    mime_type: str,
    session_id: str,
    upload_actor: str | None = None,
    source_type: DeclarationSourceType | None = None,
    intake_job_id: str | None = None,
    upload_sequence: int | None = None,
    storage_uri: str | None = None,
) -> DeclarationIntakeRecord:
    """Create immutable declaration intake metadata for an uploaded file.

    Args:
        filename: Sanitized upload filename.
        content: Uploaded file bytes.
        mime_type: Detected upload MIME type.
        session_id: Current FastHTML session identifier.
        upload_actor: Actor responsible for the upload. Defaults to session actor.
        source_type: Optional source type override.
        intake_job_id: Optional intake job ID override.
        upload_sequence: Optional sequence number within the upload batch.
        storage_uri: Optional storage pointer for the uploaded file.

    Returns:
        Declaration intake record with checksum and lineage metadata.

    Raises:
        pydantic.ValidationError: If generated metadata is invalid.
    """

    checksum = hashlib.sha256(content).hexdigest()
    job_id = intake_job_id or declaration_intake_job_id(session_id)
    actor = upload_actor or declaration_upload_actor(session_id)
    inferred_source_type = source_type or infer_declaration_source_type(filename, mime_type)
    evidence_id = _evidence_id(
        job_id=job_id,
        filename=filename,
        checksum_sha256=checksum,
        upload_sequence=upload_sequence,
    )
    resolved_storage_uri = storage_uri or declaration_storage_uri(
        intake_job_id=job_id,
        evidence_id=evidence_id,
        filename=filename,
    )
    captured_at = datetime.now(UTC).replace(microsecond=0).isoformat()
    lineage = DeclarationEvidenceLineage(
        evidence_id=evidence_id,
        intake_job_id=job_id,
        source_type=inferred_source_type,
        checksum_sha256=checksum,
        upload_actor=actor,
        original_filename=filename,
        upload_sequence=upload_sequence,
        storage_uri=resolved_storage_uri,
        captured_at=captured_at,
    )
    return DeclarationIntakeRecord(
        evidence_id=evidence_id,
        intake_job_id=job_id,
        filename=filename,
        source_type=inferred_source_type,
        upload_actor=actor,
        checksum_sha256=checksum,
        mime_type=mime_type,
        size_bytes=len(content),
        upload_sequence=upload_sequence,
        storage_uri=resolved_storage_uri,
        lineage=lineage,
    )


def _evidence_id(
    *,
    job_id: str,
    filename: str,
    checksum_sha256: str,
    upload_sequence: int | None = None,
) -> str:
    sequence_part = "" if upload_sequence is None else f"|{upload_sequence}"
    seed = f"{job_id}|{Path(filename).name}|{checksum_sha256}{sequence_part}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return f"ev-{digest}"
