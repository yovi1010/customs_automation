"""Product master contracts and decision history persistence helpers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self, TypeAlias

from pydantic import BaseModel, Field, model_validator

from customs_assistant.core.config import get_config

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from customs_assistant.core.models import ConfidenceLevel

ProductRecordStatus: TypeAlias = Literal["active", "inactive", "archived"]
ProductDecisionStatus: TypeAlias = Literal[
    "current",
    "needs_review",
    "superseded",
    "expired",
    "revoked",
]
ProductIdentifierType: TypeAlias = Literal[
    "sku",
    "gtin",
    "ean",
    "upc",
    "manufacturer_part",
    "supplier_part",
    "internal",
    "other",
]
ProductEvidenceType: TypeAlias = Literal[
    "invoice",
    "packing_list",
    "transport_document",
    "certificate",
    "supplier_declaration",
    "bom",
    "product_specification",
    "product_master",
    "bti",
    "ecj",
    "review_note",
    "other",
]
OriginPreferenceStatus: TypeAlias = Literal[
    "preferential",
    "non_preferential",
    "not_applicable",
    "needs_review",
]
ValuationBasisType: TypeAlias = Literal[
    "transaction_value",
    "identical_goods",
    "similar_goods",
    "deductive",
    "computed",
    "fallback",
    "review_note",
]
ProductChangeType: TypeAlias = Literal[
    "created",
    "updated",
    "classification_added",
    "origin_added",
    "valuation_note_added",
    "evidence_attached",
    "signoff_recorded",
    "decision_superseded",
    "archived",
]
ProductMetadataValue: TypeAlias = str | int | float | bool | None

_SQLITE_SCHEMA_VERSION = "1"


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _prefixed_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


class ProductMasterNotFoundError(RuntimeError):
    """Raised when a product master record cannot be found.

    Args:
        message: Error message supplied to the runtime exception.

    Returns:
        Runtime exception instance.

    Raises:
        None.
    """


class ProductValidityPeriod(BaseModel):
    """Validity window for product records and reusable decisions.

    Args:
        valid_from: First date on which the record or decision can be relied on.
        valid_to: Final date on which the record or decision can be relied on.

    Returns:
        A validated validity period.

    Raises:
        pydantic.ValidationError: If ``valid_to`` is before ``valid_from``.
    """

    valid_from: date | None = None
    valid_to: date | None = None

    @model_validator(mode="after")
    def _validate_date_order(self) -> Self:
        if self.valid_from is not None and self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to cannot be before valid_from")
        return self

    def is_active_on(self, reference_date: date | None = None) -> bool:
        """Return whether the validity period covers a reference date.

        Args:
            reference_date: Date to test. Defaults to the current UTC date.

        Returns:
            ``True`` when the period is active on the reference date.

        Raises:
            None.
        """

        checked_date = reference_date or datetime.now(UTC).date()
        if self.valid_from is not None and checked_date < self.valid_from:
            return False
        return not (self.valid_to is not None and checked_date > self.valid_to)


class ProductIdentifier(BaseModel):
    """External or internal identifier attached to a product record.

    Args:
        identifier_type: Stable identifier family such as SKU, GTIN, or supplier part.
        value: Identifier value.
        issuer: Optional issuer or trading partner that assigned the identifier.
        primary: Whether this identifier is the preferred lookup key.

    Returns:
        A validated product identifier.

    Raises:
        pydantic.ValidationError: If the identifier value is empty.
    """

    identifier_type: ProductIdentifierType
    value: str = Field(min_length=1)
    issuer: str | None = None
    primary: bool = False


class ProductEvidenceAttachment(BaseModel):
    """Evidence attachment reference held by the product master.

    Args:
        evidence_id: Stable evidence identifier.
        evidence_type: Source family for the attachment.
        filename: Display filename when available.
        storage_uri: Immutable storage pointer.
        checksum_sha256: SHA-256 checksum when available.
        mime_type: MIME type when available.
        linked_decision_ids: Decisions supported by this evidence.
        attached_at: UTC timestamp when the evidence reference was captured.
        attached_by: Opaque actor reference for the attachment action.
        notes: Reviewer-facing notes.

    Returns:
        A validated evidence attachment reference.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    evidence_id: str = Field(default_factory=lambda: _prefixed_id("ev"))
    evidence_type: ProductEvidenceType
    filename: str = ""
    storage_uri: str | None = None
    checksum_sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    mime_type: str | None = None
    linked_decision_ids: list[str] = Field(default_factory=list)
    attached_at: datetime = Field(default_factory=_utc_now)
    attached_by: str = "system"
    notes: str = ""


class ReviewerSignoffReference(BaseModel):
    """Reference to reviewer signoff captured outside this foundation.

    Args:
        signoff_id: Stable identifier for the signoff record.
        linked_decision_id: Decision covered by the signoff, when applicable.
        reviewer_actor: Opaque reviewer actor reference.
        signed_at: UTC timestamp when signoff occurred.
        status: Current signoff reference status.
        reference_uri: Optional link to the source signoff or ticket.
        notes: Reviewer-facing notes.

    Returns:
        A validated signoff reference.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    signoff_id: str = Field(default_factory=lambda: _prefixed_id("signoff"))
    linked_decision_id: str | None = None
    reviewer_actor: str
    signed_at: datetime = Field(default_factory=_utc_now)
    status: Literal["signed", "withdrawn", "superseded"] = "signed"
    reference_uri: str | None = None
    notes: str = ""


class ProductClassificationDecision(BaseModel):
    """Prior or current classification decision stored for a product.

    Args:
        decision_id: Stable classification decision identifier.
        taric_code: TARIC or CN code selected for the product.
        description: Classification description shown to reviewers.
        confidence: Classification confidence level.
        rationale: Short explanation or legal basis summary.
        source: Source of the decision, such as chat, batch import, or manual review.
        decided_at: UTC timestamp when the decision was made.
        validity: Decision validity window.
        status: Decision lifecycle state.
        evidence_ids: Evidence attachment IDs supporting the decision.
        signoff_ids: Reviewer signoff references supporting the decision.
        supersedes_decision_id: Previous decision superseded by this one.
        model_provider: LLM provider used when relevant.
        model_id: LLM model used when relevant.
        prompt_sha: Prompt hash used when relevant.
        taric_version: TARIC data version used for the decision.

    Returns:
        A validated classification decision.

    Raises:
        pydantic.ValidationError: If the TARIC code or lifecycle state is invalid.
    """

    decision_id: str = Field(default_factory=lambda: _prefixed_id("cls"))
    taric_code: str = Field(pattern=r"^\d{8}(\d{2})?$")
    description: str
    confidence: ConfidenceLevel | None = None
    rationale: str = ""
    source: str = "product_master"
    decided_at: datetime = Field(default_factory=_utc_now)
    validity: ProductValidityPeriod = Field(default_factory=ProductValidityPeriod)
    status: ProductDecisionStatus = "current"
    evidence_ids: list[str] = Field(default_factory=list)
    signoff_ids: list[str] = Field(default_factory=list)
    supersedes_decision_id: str | None = None
    model_provider: str = ""
    model_id: str = ""
    prompt_sha: str = ""
    taric_version: str = ""

    def is_active_on(self, reference_date: date | None = None) -> bool:
        """Return whether this classification is current on a reference date.

        Args:
            reference_date: Date to test. Defaults to the current UTC date.

        Returns:
            ``True`` when the decision status and validity window are active.

        Raises:
            None.
        """

        return self.status == "current" and self.validity.is_active_on(reference_date)


class ProductOriginDetermination(BaseModel):
    """Preferential or non-preferential origin determination for a product.

    Args:
        decision_id: Stable origin decision identifier.
        country_of_origin: Country determined or claimed for origin.
        target_market: Import or export market for the determination.
        trade_agreement: Agreement used for preferential-origin analysis.
        preference_status: Preferential status result.
        proof_reference: Proof of origin or supplier declaration reference.
        manufacturing_summary: Summary of manufacturing or BOM basis.
        rationale: Short explanation or rule basis summary.
        decided_at: UTC timestamp when the determination was made.
        validity: Determination validity window.
        status: Decision lifecycle state.
        evidence_ids: Evidence attachment IDs supporting the determination.
        signoff_ids: Reviewer signoff references supporting the determination.
        supersedes_decision_id: Previous origin decision superseded by this one.

    Returns:
        A validated origin determination.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    decision_id: str = Field(default_factory=lambda: _prefixed_id("orig"))
    country_of_origin: str
    target_market: str | None = None
    trade_agreement: str | None = None
    preference_status: OriginPreferenceStatus = "needs_review"
    proof_reference: str | None = None
    manufacturing_summary: str = ""
    rationale: str = ""
    decided_at: datetime = Field(default_factory=_utc_now)
    validity: ProductValidityPeriod = Field(default_factory=ProductValidityPeriod)
    status: ProductDecisionStatus = "current"
    evidence_ids: list[str] = Field(default_factory=list)
    signoff_ids: list[str] = Field(default_factory=list)
    supersedes_decision_id: str | None = None

    def is_active_on(self, reference_date: date | None = None) -> bool:
        """Return whether this origin determination is current on a reference date.

        Args:
            reference_date: Date to test. Defaults to the current UTC date.

        Returns:
            ``True`` when the decision status and validity window are active.

        Raises:
            None.
        """

        return self.status == "current" and self.validity.is_active_on(reference_date)


class ProductValuationNote(BaseModel):
    """Valuation basis or reviewer note retained for future declarations.

    Args:
        decision_id: Stable valuation note identifier.
        basis_type: UCC valuation basis or note family.
        valuation_method: Human-readable valuation method label.
        incoterm: Incoterm associated with the note, when applicable.
        currency: Currency for referenced values.
        customs_value_basis: Reviewer-facing customs value basis summary.
        notes: Detailed valuation note.
        decided_at: UTC timestamp when the note was captured.
        validity: Note validity window.
        status: Note lifecycle state.
        evidence_ids: Evidence attachment IDs supporting the note.
        signoff_ids: Reviewer signoff references supporting the note.
        supersedes_decision_id: Previous valuation note superseded by this one.

    Returns:
        A validated valuation note.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    decision_id: str = Field(default_factory=lambda: _prefixed_id("val"))
    basis_type: ValuationBasisType = "transaction_value"
    valuation_method: str = "Transaction Value (Article 70)"
    incoterm: str | None = None
    currency: str = "EUR"
    customs_value_basis: str = ""
    notes: str = ""
    decided_at: datetime = Field(default_factory=_utc_now)
    validity: ProductValidityPeriod = Field(default_factory=ProductValidityPeriod)
    status: ProductDecisionStatus = "current"
    evidence_ids: list[str] = Field(default_factory=list)
    signoff_ids: list[str] = Field(default_factory=list)
    supersedes_decision_id: str | None = None

    def is_active_on(self, reference_date: date | None = None) -> bool:
        """Return whether this valuation note is current on a reference date.

        Args:
            reference_date: Date to test. Defaults to the current UTC date.

        Returns:
            ``True`` when the note status and validity window are active.

        Raises:
            None.
        """

        return self.status == "current" and self.validity.is_active_on(reference_date)


class ProductMasterChange(BaseModel):
    """Immutable change-history entry for a product master record.

    Args:
        change_id: Stable change identifier.
        product_id: Product master record affected by the change.
        changed_at: UTC timestamp when the change was stored.
        changed_by: Opaque actor reference for the change.
        change_type: Machine-readable change category.
        summary: Human-readable summary.
        before_checksum: Product decision fingerprint before the change.
        after_checksum: Product decision fingerprint after the change.
        related_decision_id: Decision involved in the change, when applicable.
        related_evidence_id: Evidence involved in the change, when applicable.

    Returns:
        A validated change-history entry.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    change_id: str = Field(default_factory=lambda: _prefixed_id("chg"))
    product_id: str
    changed_at: datetime = Field(default_factory=_utc_now)
    changed_by: str = "system"
    change_type: ProductChangeType
    summary: str
    before_checksum: str | None = None
    after_checksum: str
    related_decision_id: str | None = None
    related_evidence_id: str | None = None


class ProductMasterRecord(BaseModel):
    """Persistent product record with reusable customs decision history.

    Args:
        product_id: Stable product master identifier.
        sku: Preferred SKU or item master key.
        display_name: Short product name.
        description: Product description used for customs decisions.
        status: Product master lifecycle state.
        identifiers: Additional internal or external product identifiers.
        validity: Product record validity window.
        classifications: Prior and current classification decisions.
        origin_determinations: Prior and current origin determinations.
        valuation_notes: Prior and current valuation notes.
        evidence_attachments: Evidence references linked to the product.
        reviewer_signoffs: References to reviewer signoff records.
        change_history: Immutable product master change history.
        metadata: Scalar import-mapping metadata.
        created_at: UTC timestamp when the product record was first stored.
        updated_at: UTC timestamp when the product record was last changed.

    Returns:
        A validated product master record.

    Raises:
        pydantic.ValidationError: If duplicate identifiers or decision IDs are supplied.
    """

    product_id: str = Field(default_factory=lambda: _prefixed_id("prod"))
    sku: str | None = None
    display_name: str
    description: str
    status: ProductRecordStatus = "active"
    identifiers: list[ProductIdentifier] = Field(default_factory=list)
    validity: ProductValidityPeriod = Field(default_factory=ProductValidityPeriod)
    classifications: list[ProductClassificationDecision] = Field(default_factory=list)
    origin_determinations: list[ProductOriginDetermination] = Field(default_factory=list)
    valuation_notes: list[ProductValuationNote] = Field(default_factory=list)
    evidence_attachments: list[ProductEvidenceAttachment] = Field(default_factory=list)
    reviewer_signoffs: list[ReviewerSignoffReference] = Field(default_factory=list)
    change_history: list[ProductMasterChange] = Field(default_factory=list)
    metadata: dict[str, ProductMetadataValue] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)

    @model_validator(mode="after")
    def _validate_unique_references(self) -> Self:
        self._ensure_unique(
            "product identifier",
            (
                f"{identifier.identifier_type}:{identifier.issuer or ''}:{identifier.value}"
                for identifier in self.identifiers
            ),
        )
        self._ensure_unique(
            "classification decision",
            (decision.decision_id for decision in self.classifications),
        )
        self._ensure_unique(
            "origin decision",
            (decision.decision_id for decision in self.origin_determinations),
        )
        self._ensure_unique(
            "valuation note",
            (note.decision_id for note in self.valuation_notes),
        )
        self._ensure_unique(
            "evidence",
            (attachment.evidence_id for attachment in self.evidence_attachments),
        )
        self._ensure_unique(
            "signoff",
            (signoff.signoff_id for signoff in self.reviewer_signoffs),
        )
        self._ensure_unique(
            "change",
            (change.change_id for change in self.change_history),
        )
        return self

    def current_classification(
        self,
        reference_date: date | None = None,
    ) -> ProductClassificationDecision | None:
        """Return the latest active classification decision.

        Args:
            reference_date: Date to evaluate decision validity.

        Returns:
            Latest active classification decision, or ``None``.

        Raises:
            None.
        """

        return _latest_active(self.classifications, reference_date)

    def current_origin(
        self,
        reference_date: date | None = None,
    ) -> ProductOriginDetermination | None:
        """Return the latest active origin determination.

        Args:
            reference_date: Date to evaluate decision validity.

        Returns:
            Latest active origin determination, or ``None``.

        Raises:
            None.
        """

        return _latest_active(self.origin_determinations, reference_date)

    def current_valuation_note(
        self,
        reference_date: date | None = None,
    ) -> ProductValuationNote | None:
        """Return the latest active valuation note.

        Args:
            reference_date: Date to evaluate note validity.

        Returns:
            Latest active valuation note, or ``None``.

        Raises:
            None.
        """

        return _latest_active(self.valuation_notes, reference_date)

    @staticmethod
    def _ensure_unique(label: str, values: Iterable[str]) -> None:
        seen: set[str] = set()
        for value in values:
            if value in seen:
                raise ValueError(f"duplicate {label} id: {value}")
            seen.add(value)


class ProductDecisionReuseCandidate(BaseModel):
    """Reusable product-master decisions for a repeat shipment.

    Args:
        product: Matched product master record.
        classification: Current classification decision, when active.
        origin: Current origin determination, when active.
        valuation_note: Current valuation note, when active.
        match_reasons: Why this record matched the input.
        score: Deterministic reuse score from 0 to 1.
        importer_match: Whether importer-specific metadata matched.
    """

    product: ProductMasterRecord
    classification: ProductClassificationDecision | None = None
    origin: ProductOriginDetermination | None = None
    valuation_note: ProductValuationNote | None = None
    match_reasons: tuple[str, ...] = Field(default_factory=tuple)
    score: float = Field(ge=0, le=1)
    importer_match: bool = False


class ProductMasterRepository:
    """Async SQLite repository for product master records and decision history.

    Args:
        db_path: Optional SQLite database path. Defaults to ``get_config()``.

    Returns:
        Repository instance ready for async persistence operations.

    Raises:
        None.
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        configured_path = db_path if db_path is not None else get_config().product_master_db_path
        self.db_path = Path(configured_path)
        self._schema_ready = False
        self._schema_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Create product master tables and indexes if needed.

        Args:
            None.

        Returns:
            None.

        Raises:
            sqlite3.Error: If SQLite cannot create or migrate the schema.
        """

        if self._schema_ready:
            return
        async with self._schema_lock:
            if not self._schema_ready:
                await asyncio.to_thread(self._initialize_sync)
                self._schema_ready = True

    async def save_product(
        self,
        record: ProductMasterRecord,
        *,
        changed_by: str = "system",
        summary: str = "Updated product master record",
    ) -> ProductMasterRecord:
        """Persist a product master record and append change history when changed.

        Args:
            record: Product master record to store.
            changed_by: Opaque actor reference for the change history entry.
            summary: Human-readable change summary.

        Returns:
            Persisted product record, including generated change history.

        Raises:
            sqlite3.Error: If SQLite cannot persist the record.
            pydantic.ValidationError: If the stored product payload is invalid.
        """

        await self.initialize()
        return await asyncio.to_thread(
            self._save_product_sync,
            record,
            changed_by,
            summary,
            "updated",
            None,
            None,
        )

    async def get_product(self, product_id: str) -> ProductMasterRecord | None:
        """Return one product master record by ID.

        Args:
            product_id: Product master identifier.

        Returns:
            Product record when found, otherwise ``None``.

        Raises:
            sqlite3.Error: If SQLite cannot read the record.
        """

        await self.initialize()
        return await asyncio.to_thread(self._get_product_sync, product_id)

    async def find_by_sku(self, sku: str) -> ProductMasterRecord | None:
        """Return one product master record by SKU.

        Args:
            sku: Product SKU to look up.

        Returns:
            Product record when found, otherwise ``None``.

        Raises:
            sqlite3.Error: If SQLite cannot read the record.
        """

        await self.initialize()
        return await asyncio.to_thread(self._find_by_sku_sync, sku)

    async def list_products(self, *, status: ProductRecordStatus | None = None) -> list[ProductMasterRecord]:
        """Return product master records for monitoring and review workflows.

        Args:
            status: Optional product lifecycle status filter.

        Returns:
            Product records ordered by SKU and product ID.

        Raises:
            sqlite3.Error: If SQLite cannot query the product records.
        """

        await self.initialize()
        return await asyncio.to_thread(self._list_products_sync, status)

    async def list_products_by_taric(
        self,
        taric_code: str,
        *,
        reference_date: date | None = None,
    ) -> list[ProductMasterRecord]:
        """Return products with classifications for a TARIC or CN code.

        Args:
            taric_code: TARIC or CN code to match.
            reference_date: Optional decision validity date filter.

        Returns:
            Matching product records ordered by SKU and product ID.

        Raises:
            sqlite3.Error: If SQLite cannot query the decision index.
        """

        await self.initialize()
        return await asyncio.to_thread(
            self._list_products_by_taric_sync,
            taric_code,
            reference_date,
        )

    async def find_reuse_candidates(
        self,
        *,
        description: str,
        sku: str | None = None,
        importer_id: str | None = None,
        reference_date: date | None = None,
        limit: int = 5,
    ) -> list[ProductDecisionReuseCandidate]:
        """Return safe product-master reuse candidates.

        Args:
            description: Repeat product description from a shipment or draft.
            sku: Optional SKU or item master key.
            importer_id: Optional importer key used only for matching metadata.
            reference_date: Date for active decision validity.
            limit: Maximum number of candidates.

        Returns:
            Candidate records with current classification, origin, and valuation
            decisions ready for reviewer reuse.

        Raises:
            sqlite3.Error: If SQLite cannot query product records.
        """

        products = await self.list_products(status="active")
        candidates = [
            candidate
            for candidate in (
                _reuse_candidate_for_product(
                    product,
                    description=description,
                    sku=sku,
                    importer_id=importer_id,
                    reference_date=reference_date,
                )
                for product in products
            )
            if candidate is not None
        ]
        return sorted(candidates, key=lambda item: item.score, reverse=True)[:limit]

    async def add_classification_decision(
        self,
        product_id: str,
        decision: ProductClassificationDecision,
        *,
        changed_by: str = "system",
    ) -> ProductMasterRecord:
        """Append a classification decision to a product record.

        Args:
            product_id: Product master identifier.
            decision: Classification decision to append.
            changed_by: Opaque actor reference for the change history entry.

        Returns:
            Updated product master record.

        Raises:
            ProductMasterNotFoundError: If the product does not exist.
        """

        def mutate(record: ProductMasterRecord) -> ProductMasterRecord:
            return record.model_copy(update={"classifications": [*record.classifications, decision]})

        return await self._mutate_product(
            product_id,
            mutate,
            changed_by=changed_by,
            summary=f"Added classification decision {decision.decision_id}",
            change_type="classification_added",
            related_decision_id=decision.decision_id,
        )

    async def add_origin_determination(
        self,
        product_id: str,
        determination: ProductOriginDetermination,
        *,
        changed_by: str = "system",
    ) -> ProductMasterRecord:
        """Append an origin determination to a product record.

        Args:
            product_id: Product master identifier.
            determination: Origin determination to append.
            changed_by: Opaque actor reference for the change history entry.

        Returns:
            Updated product master record.

        Raises:
            ProductMasterNotFoundError: If the product does not exist.
        """

        def mutate(record: ProductMasterRecord) -> ProductMasterRecord:
            return record.model_copy(
                update={"origin_determinations": [*record.origin_determinations, determination]}
            )

        return await self._mutate_product(
            product_id,
            mutate,
            changed_by=changed_by,
            summary=f"Added origin determination {determination.decision_id}",
            change_type="origin_added",
            related_decision_id=determination.decision_id,
        )

    async def add_valuation_note(
        self,
        product_id: str,
        note: ProductValuationNote,
        *,
        changed_by: str = "system",
    ) -> ProductMasterRecord:
        """Append a valuation note to a product record.

        Args:
            product_id: Product master identifier.
            note: Valuation note to append.
            changed_by: Opaque actor reference for the change history entry.

        Returns:
            Updated product master record.

        Raises:
            ProductMasterNotFoundError: If the product does not exist.
        """

        def mutate(record: ProductMasterRecord) -> ProductMasterRecord:
            return record.model_copy(update={"valuation_notes": [*record.valuation_notes, note]})

        return await self._mutate_product(
            product_id,
            mutate,
            changed_by=changed_by,
            summary=f"Added valuation note {note.decision_id}",
            change_type="valuation_note_added",
            related_decision_id=note.decision_id,
        )

    async def attach_evidence(
        self,
        product_id: str,
        attachment: ProductEvidenceAttachment,
        *,
        changed_by: str = "system",
    ) -> ProductMasterRecord:
        """Attach evidence metadata to a product record.

        Args:
            product_id: Product master identifier.
            attachment: Evidence attachment reference to append.
            changed_by: Opaque actor reference for the change history entry.

        Returns:
            Updated product master record.

        Raises:
            ProductMasterNotFoundError: If the product does not exist.
        """

        def mutate(record: ProductMasterRecord) -> ProductMasterRecord:
            return record.model_copy(
                update={"evidence_attachments": [*record.evidence_attachments, attachment]}
            )

        return await self._mutate_product(
            product_id,
            mutate,
            changed_by=changed_by,
            summary=f"Attached evidence {attachment.evidence_id}",
            change_type="evidence_attached",
            related_evidence_id=attachment.evidence_id,
        )

    async def record_reviewer_signoff(
        self,
        product_id: str,
        signoff: ReviewerSignoffReference,
        *,
        changed_by: str = "system",
    ) -> ProductMasterRecord:
        """Record a reviewer signoff reference on a product record.

        Args:
            product_id: Product master identifier.
            signoff: Signoff reference to append.
            changed_by: Opaque actor reference for the change history entry.

        Returns:
            Updated product master record.

        Raises:
            ProductMasterNotFoundError: If the product does not exist.
        """

        def mutate(record: ProductMasterRecord) -> ProductMasterRecord:
            return record.model_copy(update={"reviewer_signoffs": [*record.reviewer_signoffs, signoff]})

        return await self._mutate_product(
            product_id,
            mutate,
            changed_by=changed_by,
            summary=f"Recorded signoff {signoff.signoff_id}",
            change_type="signoff_recorded",
            related_decision_id=signoff.linked_decision_id,
        )

    async def _mutate_product(
        self,
        product_id: str,
        mutator: Callable[[ProductMasterRecord], ProductMasterRecord],
        *,
        changed_by: str,
        summary: str,
        change_type: ProductChangeType,
        related_decision_id: str | None = None,
        related_evidence_id: str | None = None,
    ) -> ProductMasterRecord:
        await self.initialize()
        return await asyncio.to_thread(
            self._mutate_product_sync,
            product_id,
            mutator,
            changed_by,
            summary,
            change_type,
            related_decision_id,
            related_evidence_id,
        )

    def _initialize_sync(self) -> None:
        self._ensure_parent_dir()
        with self._connect() as conn:
            self._ensure_schema(conn)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_parent_dir(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS product_master_schema (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                schema_version TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS product_master_records (
                product_id TEXT PRIMARY KEY,
                sku TEXT,
                display_name TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                payload_checksum TEXT NOT NULL,
                active_taric_code TEXT,
                active_origin_country TEXT,
                valid_from TEXT,
                valid_to TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_product_master_sku
                ON product_master_records(sku)
                WHERE sku IS NOT NULL AND sku != '';
            CREATE INDEX IF NOT EXISTS idx_product_master_status
                ON product_master_records(status);
            CREATE INDEX IF NOT EXISTS idx_product_master_active_taric
                ON product_master_records(active_taric_code);
            CREATE INDEX IF NOT EXISTS idx_product_master_active_origin
                ON product_master_records(active_origin_country);

            CREATE TABLE IF NOT EXISTS product_decision_index (
                product_id TEXT NOT NULL,
                decision_id TEXT NOT NULL,
                decision_type TEXT NOT NULL,
                status TEXT NOT NULL,
                reference_code TEXT,
                country_code TEXT,
                agreement TEXT,
                valid_from TEXT,
                valid_to TEXT,
                decided_at TEXT NOT NULL,
                payload_checksum TEXT NOT NULL,
                PRIMARY KEY (product_id, decision_id),
                FOREIGN KEY (product_id)
                    REFERENCES product_master_records(product_id)
                    ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_product_decision_reference
                ON product_decision_index(decision_type, reference_code);
            CREATE INDEX IF NOT EXISTS idx_product_decision_country
                ON product_decision_index(decision_type, country_code);
            CREATE INDEX IF NOT EXISTS idx_product_decision_validity
                ON product_decision_index(status, valid_from, valid_to);
            """
        )
        conn.execute(
            """
            INSERT INTO product_master_schema (id, schema_version, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                schema_version = excluded.schema_version,
                updated_at = excluded.updated_at
            """,
            (_SQLITE_SCHEMA_VERSION, _utc_now().isoformat()),
        )

    def _save_product_sync(
        self,
        record: ProductMasterRecord,
        changed_by: str,
        summary: str,
        change_type: ProductChangeType,
        related_decision_id: str | None,
        related_evidence_id: str | None,
    ) -> ProductMasterRecord:
        with self._connect() as conn:
            return self._save_product_in_conn(
                conn,
                record,
                changed_by,
                summary,
                change_type,
                related_decision_id,
                related_evidence_id,
            )

    def _save_product_in_conn(
        self,
        conn: sqlite3.Connection,
        record: ProductMasterRecord,
        changed_by: str,
        summary: str,
        change_type: ProductChangeType,
        related_decision_id: str | None,
        related_evidence_id: str | None,
    ) -> ProductMasterRecord:
        existing_row = conn.execute(
            "SELECT payload_json, payload_checksum FROM product_master_records WHERE product_id = ?",
            (record.product_id,),
        ).fetchone()
        existing_record = (
            ProductMasterRecord.model_validate_json(existing_row["payload_json"])
            if existing_row is not None
            else None
        )
        before_checksum = str(existing_row["payload_checksum"]) if existing_row is not None else None
        preserved_history = _merge_change_history(existing_record, record)
        now = _utc_now()
        candidate = record.model_copy(
            update={
                "created_at": existing_record.created_at if existing_record is not None else record.created_at,
                "updated_at": now,
                "change_history": preserved_history,
            },
        )
        after_checksum = _business_checksum(candidate)
        if before_checksum == after_checksum and existing_record is not None:
            return existing_record

        resolved_change_type: ProductChangeType = "created" if existing_record is None else change_type
        change_summary = "Created product master record" if existing_record is None else summary
        change = ProductMasterChange(
            product_id=candidate.product_id,
            changed_at=now,
            changed_by=changed_by,
            change_type=resolved_change_type,
            summary=change_summary,
            before_checksum=before_checksum,
            after_checksum=after_checksum,
            related_decision_id=related_decision_id,
            related_evidence_id=related_evidence_id,
        )
        stored = candidate.model_copy(
            update={
                "change_history": [*candidate.change_history, change],
                "updated_at": now,
            },
        )
        stored = ProductMasterRecord.model_validate_json(stored.model_dump_json())
        payload_json = stored.model_dump_json()
        active_classification = stored.current_classification()
        active_origin = stored.current_origin()
        conn.execute(
            """
            INSERT INTO product_master_records (
                product_id, sku, display_name, description, status, payload_json,
                payload_checksum, active_taric_code, active_origin_country,
                valid_from, valid_to, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(product_id) DO UPDATE SET
                sku = excluded.sku,
                display_name = excluded.display_name,
                description = excluded.description,
                status = excluded.status,
                payload_json = excluded.payload_json,
                payload_checksum = excluded.payload_checksum,
                active_taric_code = excluded.active_taric_code,
                active_origin_country = excluded.active_origin_country,
                valid_from = excluded.valid_from,
                valid_to = excluded.valid_to,
                created_at = excluded.created_at,
                updated_at = excluded.updated_at
            """,
            (
                stored.product_id,
                stored.sku,
                stored.display_name,
                stored.description,
                stored.status,
                payload_json,
                after_checksum,
                active_classification.taric_code if active_classification is not None else None,
                active_origin.country_of_origin if active_origin is not None else None,
                _date_to_text(stored.validity.valid_from),
                _date_to_text(stored.validity.valid_to),
                stored.created_at.isoformat(),
                stored.updated_at.isoformat(),
            ),
        )
        self._replace_decision_index(conn, stored)
        return stored

    def _replace_decision_index(
        self,
        conn: sqlite3.Connection,
        record: ProductMasterRecord,
    ) -> None:
        conn.execute("DELETE FROM product_decision_index WHERE product_id = ?", (record.product_id,))
        for decision in record.classifications:
            self._insert_decision_index(
                conn,
                product_id=record.product_id,
                decision_id=decision.decision_id,
                decision_type="classification",
                status=decision.status,
                reference_code=decision.taric_code,
                country_code=None,
                agreement=None,
                valid_from=decision.validity.valid_from,
                valid_to=decision.validity.valid_to,
                decided_at=decision.decided_at,
                payload=decision,
            )
        for determination in record.origin_determinations:
            self._insert_decision_index(
                conn,
                product_id=record.product_id,
                decision_id=determination.decision_id,
                decision_type="origin",
                status=determination.status,
                reference_code=None,
                country_code=determination.country_of_origin,
                agreement=determination.trade_agreement,
                valid_from=determination.validity.valid_from,
                valid_to=determination.validity.valid_to,
                decided_at=determination.decided_at,
                payload=determination,
            )
        for note in record.valuation_notes:
            self._insert_decision_index(
                conn,
                product_id=record.product_id,
                decision_id=note.decision_id,
                decision_type="valuation",
                status=note.status,
                reference_code=note.basis_type,
                country_code=None,
                agreement=None,
                valid_from=note.validity.valid_from,
                valid_to=note.validity.valid_to,
                decided_at=note.decided_at,
                payload=note,
            )

    def _insert_decision_index(
        self,
        conn: sqlite3.Connection,
        *,
        product_id: str,
        decision_id: str,
        decision_type: Literal["classification", "origin", "valuation"],
        status: ProductDecisionStatus,
        reference_code: str | None,
        country_code: str | None,
        agreement: str | None,
        valid_from: date | None,
        valid_to: date | None,
        decided_at: datetime,
        payload: BaseModel,
    ) -> None:
        conn.execute(
            """
            INSERT INTO product_decision_index (
                product_id, decision_id, decision_type, status, reference_code,
                country_code, agreement, valid_from, valid_to, decided_at,
                payload_checksum
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                product_id,
                decision_id,
                decision_type,
                status,
                reference_code,
                country_code,
                agreement,
                _date_to_text(valid_from),
                _date_to_text(valid_to),
                decided_at.isoformat(),
                _payload_checksum(payload),
            ),
        )

    def _get_product_sync(self, product_id: str) -> ProductMasterRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM product_master_records WHERE product_id = ?",
                (product_id,),
            ).fetchone()
        return ProductMasterRecord.model_validate_json(row["payload_json"]) if row is not None else None

    def _find_by_sku_sync(self, sku: str) -> ProductMasterRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM product_master_records WHERE sku = ?",
                (sku,),
            ).fetchone()
        return ProductMasterRecord.model_validate_json(row["payload_json"]) if row is not None else None

    def _list_products_sync(
        self,
        status: ProductRecordStatus | None,
    ) -> list[ProductMasterRecord]:
        params: list[str] = []
        where_clause = ""
        if status is not None:
            where_clause = "WHERE status = ?"
            params.append(status)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT payload_json
                FROM product_master_records
                {where_clause}
                ORDER BY COALESCE(sku, ''), product_id
                """,
                tuple(params),
            ).fetchall()
        return [ProductMasterRecord.model_validate_json(row["payload_json"]) for row in rows]

    def _list_products_by_taric_sync(
        self,
        taric_code: str,
        reference_date: date | None,
    ) -> list[ProductMasterRecord]:
        normalized_code = "".join(character for character in taric_code if character.isdigit())
        params: list[object] = [
            "classification",
            normalized_code,
            f"{normalized_code}%",
            normalized_code,
        ]
        clauses = [
            "pdi.decision_type = ?",
            "(pdi.reference_code = ? OR pdi.reference_code LIKE ? OR ? LIKE pdi.reference_code || '%')",
        ]
        if reference_date is not None:
            params.extend([reference_date.isoformat(), reference_date.isoformat()])
            clauses.extend(
                [
                    "(pdi.valid_from IS NULL OR pdi.valid_from <= ?)",
                    "(pdi.valid_to IS NULL OR pdi.valid_to >= ?)",
                ]
            )
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT pmr.payload_json, pmr.sku, pmr.product_id
                FROM product_master_records pmr
                JOIN product_decision_index pdi ON pdi.product_id = pmr.product_id
                WHERE """
                + " AND ".join(clauses)
                + """
                ORDER BY COALESCE(pmr.sku, ''), pmr.product_id
                """,
                tuple(params),
            ).fetchall()
        return [ProductMasterRecord.model_validate_json(row["payload_json"]) for row in rows]

    def _mutate_product_sync(
        self,
        product_id: str,
        mutator: Callable[[ProductMasterRecord], ProductMasterRecord],
        changed_by: str,
        summary: str,
        change_type: ProductChangeType,
        related_decision_id: str | None,
        related_evidence_id: str | None,
    ) -> ProductMasterRecord:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM product_master_records WHERE product_id = ?",
                (product_id,),
            ).fetchone()
            if row is None:
                raise ProductMasterNotFoundError(f"Product master record not found: {product_id}")
            record = ProductMasterRecord.model_validate_json(row["payload_json"])
            updated = mutator(record)
            return self._save_product_in_conn(
                conn,
                updated,
                changed_by,
                summary,
                change_type,
                related_decision_id,
                related_evidence_id,
            )


def _date_to_text(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _latest_active(
    decisions: Iterable[
        ProductClassificationDecision | ProductOriginDetermination | ProductValuationNote
    ],
    reference_date: date | None,
) -> ProductClassificationDecision | ProductOriginDetermination | ProductValuationNote | None:
    active = [decision for decision in decisions if decision.is_active_on(reference_date)]
    if not active:
        return None
    return sorted(active, key=lambda decision: decision.decided_at, reverse=True)[0]


def _merge_change_history(
    existing: ProductMasterRecord | None,
    incoming: ProductMasterRecord,
) -> list[ProductMasterChange]:
    merged: list[ProductMasterChange] = []
    seen: set[str] = set()
    for change in [*(existing.change_history if existing is not None else []), *incoming.change_history]:
        if change.change_id in seen:
            continue
        merged.append(change)
        seen.add(change.change_id)
    return merged


def _reuse_candidate_for_product(
    product: ProductMasterRecord,
    *,
    description: str,
    sku: str | None,
    importer_id: str | None,
    reference_date: date | None,
) -> ProductDecisionReuseCandidate | None:
    reasons: list[str] = []
    score = 0.0
    if sku and product.sku and _normalize_reuse_text(sku) == _normalize_reuse_text(product.sku):
        reasons.append("sku_exact")
        score += 0.65

    input_description = _normalize_reuse_text(description)
    product_description = _normalize_reuse_text(product.description)
    if input_description and product_description:
        if input_description == product_description:
            reasons.append("description_exact")
            score += 0.5
        else:
            overlap = _token_overlap(input_description, product_description)
            if overlap >= 0.45:
                reasons.append("description_overlap")
                score += min(overlap * 0.35, 0.35)

    product_importer = str(product.metadata.get("importer_id") or "").strip()
    importer_match = False
    if product_importer:
        if not importer_id:
            return None
        importer_match = _normalize_reuse_text(product_importer) == _normalize_reuse_text(importer_id)
        if not importer_match:
            return None
        reasons.append("importer_match")
        score += 0.2

    classification = product.current_classification(reference_date)
    origin = product.current_origin(reference_date)
    valuation_note = product.current_valuation_note(reference_date)
    if classification is None and origin is None and valuation_note is None:
        return None
    if score < 0.25:
        return None
    return ProductDecisionReuseCandidate(
        product=product,
        classification=classification,
        origin=origin,
        valuation_note=valuation_note,
        match_reasons=tuple(reasons),
        score=min(score, 1.0),
        importer_match=importer_match,
    )


def _normalize_reuse_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _token_overlap(left: str, right: str) -> float:
    left_tokens = {token for token in left.split() if len(token) > 2}
    right_tokens = {token for token in right.split() if len(token) > 2}
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def _business_checksum(record: ProductMasterRecord) -> str:
    payload = record.model_dump(
        mode="json",
        exclude={"change_history", "created_at", "updated_at"},
    )
    return _hash_json(payload)


def _payload_checksum(payload: BaseModel) -> str:
    return _hash_json(payload.model_dump(mode="json"))


def _hash_json(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _rebuild_product_master_models() -> None:
    from customs_assistant.core.models import ConfidenceLevel as RuntimeConfidenceLevel

    ProductClassificationDecision.model_rebuild(
        _types_namespace={"ConfidenceLevel": RuntimeConfidenceLevel}
    )
    ProductMasterRecord.model_rebuild()


_rebuild_product_master_models()
