"""Evidence projection contracts shared by packet review and audit adapters."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.batch.document_intelligence.models import CustomsOutputVariance  # noqa: TC001

class _SurfaceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceLink(_SurfaceModel):
    """Exact reviewer navigation target for a promoted value."""

    document_id: str
    document_label: str = ""
    page_number: int | None = Field(default=None, ge=1)
    field_key: str
    excerpt: str = ""
    character_span: tuple[int, int] | None = None
    polygon: tuple[tuple[float, float], ...] | None = None
    table_id: str | None = None
    row_number: int | None = Field(default=None, ge=1)
    line_number: int | None = Field(default=None, ge=1)
    observation_ids: tuple[str, ...] = ()

    @property
    def href(self) -> str:
        page = self.page_number or 1
        return f"#source-{_fragment(self.document_id)}-page-{page}"


class ReviewFact(_SurfaceModel):
    """One displayed value and its evidence state."""

    field_key: str
    label: str
    value: str
    confidence: float | None = Field(default=None, ge=0, le=1)
    sources: tuple[SourceLink, ...] = ()
    state: Literal["confirmed", "ambiguous", "missing"] = "confirmed"
    value_origin: Literal["printed", "calculated", "inferred", "missing", "reviewer"] = "printed"


class ReviewRow(_SurfaceModel):
    """Bounded invoice-grid row."""

    line_id: str
    values: tuple[ReviewFact, ...]
    warning: str = ""


class ReviewCandidateRow(_SurfaceModel):
    """Machine candidate kept distinct from reviewed declaration rows."""

    candidate_id: str
    source_row_id: str
    source_sequence: int | None = Field(default=None, ge=1)
    source_kind: str
    strategy_name: str
    confidence: float = Field(ge=0, le=1)
    disposition: str
    values: tuple[ReviewFact, ...]
    alternatives: tuple[str, ...] = ()
    coverage_issues: tuple[str, ...] = ()
    review_state: Literal["candidate", "promoted", "corrected", "rejected"] = "candidate"


class ReviewDocument(_SurfaceModel):
    """Document/segment summary with bounded page navigation."""

    document_id: str
    title: str
    role: str
    extraction_state: str
    pages: tuple[int, ...] = ()
    page_text: tuple[tuple[int, str], ...] = ()
    source_href: str = ""


class ReviewInvoiceRelationship(_SurfaceModel):
    """Reviewer-facing relationship between two invoice representations."""

    link_id: str
    source_entity_id: str
    target_entity_id: str
    relationship: str
    decision: str


class ReviewAllocationCandidate(_SurfaceModel):
    """One exact candidate amount proposed for a charge target."""

    target_entity_id: str
    amount: str


class ReviewChargeAllocation(_SurfaceModel):
    """Review-required charge split that can be explicitly promoted."""

    charge_entity_id: str
    field_key: str
    source_amount: str
    candidates: tuple[ReviewAllocationCandidate, ...]
    review_reason: str


class ReviewApprovalBlocker(_SurfaceModel):
    """One actionable approval blocker shown without weakening its policy."""

    issue_id: str
    severity: Literal["blocking", "review"] = "blocking"
    blocks_stage: Literal["none", "evidence_approval", "decision", "filing_export"] = "none"
    message: str
    suggested_action: str = ""
    field_key: str = ""
    affected_ids: tuple[str, ...] = ()
    focus_href: str = "#invoice-review-grid"
    override_allowed: bool = False


class PacketReviewDecisionEvidence(_SurfaceModel):
    """One bounded source/value option for a packet review decision."""

    option_id: str
    document_label: str
    value: str
    source: SourceLink
    recommended: bool = False
    source_candidate_id: str = ""


class PacketReviewDecision(_SurfaceModel):
    """One grouped, source-grounded reviewer decision."""

    decision_id: str
    issue_ids: tuple[str, ...]
    severity: Literal["blocking", "review"] = "review"
    kind: Literal["choose_value", "enter_value", "choose_document", "repair_provenance"]
    target_id: str = ""
    field_key: str = ""
    field_label: str
    title: str
    instruction: str
    evidence: tuple[PacketReviewDecisionEvidence, ...] = ()
    focus_href: str = "#packet-facts-table"
    correction_href: str = ""
    supports_manual_correction: bool = False
    searched_document_roles: tuple[str, ...] = ()


class PacketReviewDecisionHistory(_SurfaceModel):
    """Compact, non-sensitive audit summary for a resolved decision."""

    decision_id: str
    field_label: str
    action_label: str
    source_label: str = ""
    resolved_at: str = ""


class PacketReviewSurface(_SurfaceModel):
    """Read-only evidence projection over immutable review and audit contracts."""

    packet_id: str
    revision: int = Field(ge=0)
    snapshot_id: str
    snapshot_sha256: str
    readiness: str
    is_approved: bool = False
    approval_blockers: tuple[ReviewApprovalBlocker, ...] = ()
    decisions: tuple[PacketReviewDecision, ...] = ()
    decision_history: tuple[PacketReviewDecisionHistory, ...] = ()
    blocker_ids: tuple[str, ...] = ()
    review_issue_ids: tuple[str, ...] = ()
    domain_statuses: tuple[str, ...] = ()
    documents: tuple[ReviewDocument, ...] = ()
    header_facts: tuple[ReviewFact, ...] = ()
    candidate_rows: tuple[ReviewCandidateRow, ...] = ()
    rows: tuple[ReviewRow, ...] = ()
    invoice_relationships: tuple[ReviewInvoiceRelationship, ...] = ()
    charge_allocations: tuple[ReviewChargeAllocation, ...] = ()
    customs_output_variances: tuple[CustomsOutputVariance, ...] = ()
    conflict_labels: tuple[str, ...] = ()
    stale_domains: tuple[str, ...] = ()
    audit_labels: tuple[str, ...] = ()

    @property
    def can_approve(self) -> bool:
        return (
            not self.is_approved
            and self.readiness not in {"blocked", "not_checked"}
            and not self.decisions
            and not self.blocker_ids
            and not any(
                blocker.severity == "blocking" for blocker in self.approval_blockers
            )
        )


def _fragment(value: str) -> str:
    return "".join(character if character.isalnum() or character in "-_" else "-" for character in value)
