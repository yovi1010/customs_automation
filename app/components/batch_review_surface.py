"""Source-grounded, bounded packet-review work surface."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from fasthtml.common import (
    H2,
    H3,
    A,
    Article,
    Aside,
    Button,
    Col,
    Colgroup,
    Details,
    Div,
    Form,
    Hidden,
    Input,
    Label,
    Li,
    P,
    Script,
    Section,
    Small,
    Span,
    Strong,
    Summary,
    Table,
    Tbody,
    Td,
    Th,
    Thead,
    Tr,
    Ul,
)
from pydantic import BaseModel, ConfigDict, Field

from app.i18n import t, t_strict
from app.review_issue_localization import (
    localize_review_issue,
    review_issue_field_label,
)
from customs_assistant.batch.document_intelligence.models import CustomsOutputVariance  # noqa: TC001
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_ROWS_PER_PAGE = 50
MAX_DOCUMENTS_PER_PAGE = 20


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
    value_origin: Literal["printed", "calculated", "reviewer"] = "printed"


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
    """UI-only projection over immutable packet review contracts."""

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


def render_packet_review_surface(
    surface: PacketReviewSurface,
    *,
    row_page: int = 1,
    document_page: int = 1,
    candidate_page: int = 1,
    error: str = "",
    stale_expected_revision: int | None = None,
):
    """Render a compact source-grounded review workspace with bounded collections."""

    row_page, shown_rows, row_pages = _page(surface.rows, row_page, MAX_ROWS_PER_PAGE)
    document_page, shown_documents, document_pages = _page(surface.documents, document_page, MAX_DOCUMENTS_PER_PAGE)
    notices = []
    if stale_expected_revision is not None:
        notices.append(
            Div(
                Strong("This review changed in another tab."),
                f" Your edit targeted revision {stale_expected_revision}; reload revision {surface.revision}.",
                cls="alert alert-warning",
                role="alert",
                data_revision_conflict="true",
            )
        )
    if error:
        notices.append(Div(error, cls="alert alert-danger", role="alert"))

    issue_count = (
        len(surface.decisions)
        if surface.decisions
        else max(
            len(surface.approval_blockers),
            len(surface.blocker_ids) + len(surface.review_issue_ids),
        )
    )
    initial_tab = "issues" if issue_count else "facts"
    first_issue_href = (
        surface.decisions[0].focus_href
        if surface.decisions
        else surface.approval_blockers[0].focus_href
        if surface.approval_blockers
        else "#packet-facts-table"
    )
    status_label = t(
        "batch.packet_status_blocked"
        if surface.readiness == "blocked"
        else "batch.packet_status_ready"
        if surface.readiness in {"ready", "ready_for_declaration"}
        else "batch.packet_status_needs_review"
    )

    return Div(
        _source_navigation_script(),
        _workspace_interaction_script(),
        Div(
            Div(
                *notices,
                Div(
                    Div(
                        H2(t("batch.packet_workspace_title"), cls="vibe-packet-workspace-title"),
                        P(
                            t("batch.packet_workspace_subtitle"),
                            cls="vibe-packet-workspace-subtitle",
                        ),
                    ),
                    Span(status_label, cls=f"vibe-packet-status-badge {surface.readiness}"),
                    cls="vibe-packet-workspace-heading",
                ),
                Div(
                    Div(
                        Span("⚠", aria_hidden="true", cls="vibe-packet-banner-icon"),
                        Span(
                            t("batch.packet_workspace_warning").format(count=issue_count)
                            if issue_count
                            else t("batch.packet_workspace_ready"),
                        ),
                        cls="vibe-packet-banner-message",
                    ),
                    A(
                        t("batch.packet_workspace_resolve_next"),
                        href=first_issue_href,
                        cls="vibe-packet-banner-action",
                    )
                    if issue_count
                    else None,
                    cls=(
                        "vibe-packet-review-banner warning"
                        if issue_count
                        else "vibe-packet-review-banner ready"
                    ),
                    role="status",
                ),
                Div(
                    Button(
                        f"{t('batch.packet_workspace_tab_issues')} ({issue_count})",
                        type="button",
                        cls=(
                            "vibe-packet-workspace-tab is-active"
                            if initial_tab == "issues"
                            else "vibe-packet-workspace-tab"
                        ),
                        aria_selected=str(initial_tab == "issues").lower(),
                        data_review_tab="issues",
                        onclick="window.setPacketReviewTab(this, 'issues')",
                    ),
                    Button(
                        f"{t('batch.packet_workspace_tab_lines')} ({len(surface.rows)})",
                        type="button",
                        cls="vibe-packet-workspace-tab",
                        aria_selected="false",
                        data_review_tab="lines",
                        onclick="window.setPacketReviewTab(this, 'lines')",
                    ),
                    Button(
                        f"{t('batch.packet_workspace_tab_facts')} ({len(surface.header_facts)})",
                        type="button",
                        cls=(
                            "vibe-packet-workspace-tab is-active"
                            if initial_tab == "facts"
                            else "vibe-packet-workspace-tab"
                        ),
                        aria_selected=str(initial_tab == "facts").lower(),
                        data_review_tab="facts",
                        onclick="window.setPacketReviewTab(this, 'facts')",
                    ),
                    cls="vibe-packet-workspace-tabs",
                    role="tablist",
                    aria_label=t("batch.packet_workspace_title"),
                ),
                _approval_triage_panel(surface, hidden=initial_tab != "issues"),
                _promoted_facts_panel(surface, hidden=initial_tab != "facts"),
                _line_review_panel(
                    surface,
                    shown_rows=shown_rows,
                    row_page=row_page,
                    row_pages=row_pages,
                    document_page=document_page,
                    hidden=initial_tab != "lines",
                ),
                cls="vibe-packet-workspace-main",
                data_review_workspace_left="true",
            ),
            _source_viewer_panel(
                surface,
                shown_documents=shown_documents,
                document_page=document_page,
                document_pages=document_pages,
                row_page=row_page,
            ),
            cls="vibe-packet-workspace",
        ),
        Div(
            A(
                f"← {t('batch.packet_workspace_upload_documents')}",
                href="/batch",
                cls="vibe-packet-back-action",
                aria_label=t("batch.packet_workspace_back_upload"),
            ),
            Div(
                Small(
                    t("batch.packet_workspace_version").format(
                        hash=surface.snapshot_sha256[:8]
                    ),
                    cls="vibe-packet-version",
                ),
                _packet_approval_control(surface),
                cls="vibe-packet-action-group",
            ),
            cls="vibe-packet-action-bar",
        ),
        id=f"packet-review-surface-{_fragment(surface.packet_id)}",
        data_revision=str(surface.revision),
        data_snapshot_sha256=surface.snapshot_sha256,
        cls="vibe-packet-review-root",
    )


def _approval_triage_panel(surface: PacketReviewSurface, *, hidden: bool) -> object:
    """Render material review items as one compact, ordered action list."""

    if surface.decisions:
        return Section(
            Div(
                H3(t("batch.packet_workspace_tab_issues"), cls="vibe-packet-section-title"),
                Span(
                    str(len(surface.decisions)),
                    cls="vibe-packet-section-count",
                ),
                cls="vibe-packet-section-heading",
            ),
            *(_packet_review_decision_card(surface, decision) for decision in surface.decisions),
            _packet_review_decision_history(surface.decision_history),
            data_review_panel="issues",
            hidden=hidden,
            cls="vibe-packet-workspace-panel",
            aria_label=t("batch.packet_approval_blockers"),
            data_approval_gate_label=t("batch.packet_approval_gate"),
            data_approval_blocker_count=str(len(surface.decisions)),
        )

    if not surface.approval_blockers and not surface.blocker_ids and not surface.review_issue_ids:
        return Section(
            Div(
                Span("✓", aria_hidden="true", cls="vibe-packet-complete-icon"),
                Div(
                    H3(
                        t("batch.packet_workspace_complete"),
                        cls="vibe-packet-section-title",
                    ),
                    A(
                        t("batch.packet_workspace_continue_to_decisions"),
                        href=f"/batch/review/{surface.packet_id}",
                        cls="vibe-packet-primary-action",
                    )
                    if surface.is_approved
                    else _packet_approval_control(surface),
                ),
                cls="vibe-packet-complete-state",
            ),
            _packet_review_decision_history(surface.decision_history),
            data_review_panel="issues",
            hidden=hidden,
            cls="vibe-packet-workspace-panel",
            aria_label=t("batch.packet_approval_blockers"),
            data_approval_gate_label=t("batch.packet_approval_gate"),
            data_approval_blocker_count="0",
        )

    return Section(
        Div(
            H3(t("batch.packet_workspace_tab_issues"), cls="vibe-packet-section-title"),
            Span(
                str(len(surface.approval_blockers)),
                cls="vibe-packet-section-count",
            ),
            cls="vibe-packet-section-heading",
        ),
        *(
            _approval_triage_card(item)
            for item in surface.approval_blockers
        ),
        _empty(t("batch.packet_workspace_ready"))
        if not surface.approval_blockers
        else None,
        data_review_panel="issues",
        hidden=hidden,
        cls="vibe-packet-workspace-panel",
        aria_label=t("batch.packet_approval_blockers"),
        data_approval_gate_label=t("batch.packet_approval_gate"),
        data_approval_blocker_count=str(len(surface.approval_blockers)),
    )


def _packet_review_decision_card(
    surface: PacketReviewSurface,
    decision: PacketReviewDecision,
) -> object:
    """Render one direct, evidence-backed packet review decision."""

    target = f"#packet-review-surface-{_fragment(surface.packet_id)}"
    controls = []
    for evidence in decision.evidence:
        if not evidence.value and decision.kind == "enter_value":
            continue
        evidence_link = _packet_review_decision_evidence_link(evidence)
        action = (
            Form(
                Button(
                    t(
                        "batch.packet_decision_link_source"
                        if decision.kind == "repair_provenance"
                        else "batch.packet_decision_use_value"
                    ),
                    type="submit",
                    cls="btn btn-sm btn-primary",
                ),
                Hidden(name="decision_id", value=decision.decision_id),
                Hidden(
                    name="action",
                    value="link_source" if decision.kind == "repair_provenance" else "select",
                ),
                Hidden(name="option_id", value=evidence.option_id),
                Hidden(name="expected_revision", value=str(surface.revision)),
                hx_post=f"/batch/packet-review/{surface.packet_id}/decision-action",
                hx_target=target,
                hx_swap="outerHTML",
                cls="vibe-packet-decision-choice-form",
            )
            if decision.kind in {"choose_value", "repair_provenance"}
            else None
        )
        controls.append(
            Div(
                Div(
                    Span(evidence.value, cls="vibe-packet-decision-value"),
                    evidence_link,
                    Span(t("batch.packet_decision_recommended"), cls="vibe-packet-decision-recommended")
                    if evidence.recommended
                    else None,
                    cls="vibe-packet-decision-evidence-copy",
                ),
                action,
                cls="vibe-packet-decision-evidence",
            )
        )
    if decision.supports_manual_correction:
        controls.append(
            Details(
                Summary(t("batch.packet_decision_enter_correction")),
                Form(
                    Label(t("batch.packet_queue_manual_placeholder"), cls="visually-hidden"),
                    Input(
                        type="text",
                        name="corrected_value",
                        placeholder=t("batch.packet_queue_manual_placeholder"),
                        required=True,
                        cls="form-control",
                    ),
                    Button(
                        t("batch.packet_workspace_save"),
                        type="submit",
                        cls="btn btn-outline-primary mt-2",
                    ),
                    Hidden(name="decision_id", value=decision.decision_id),
                    Hidden(name="action", value="manual"),
                    Hidden(name="expected_revision", value=str(surface.revision)),
                    hx_post=f"/batch/packet-review/{surface.packet_id}/decision-action",
                    hx_target=target,
                    hx_swap="outerHTML",
                    cls="vibe-packet-decision-manual-form mt-2",
                ),
                cls="vibe-packet-decision-manual",
                data_packet_decision_correction="true",
            )
        )
    if decision.kind == "choose_document":
        controls.append(
            A(
                t("batch.packet_decision_open_correction"),
                href=decision.correction_href or decision.focus_href,
                cls="btn btn-outline-primary btn-sm",
                data_packet_decision_focus=decision.decision_id,
            )
        )
    source_control = _packet_review_decision_source_control(surface, decision)
    return Article(
        Div(
            Div(
                Small(decision.field_label, cls="vibe-packet-triage-kicker"),
                H3(decision.title, cls="vibe-packet-triage-heading"),
            ),
            Span(
                t(
                    "batch.packet_workspace_blocking"
                    if decision.severity == "blocking"
                    else "batch.packet_workspace_review"
                ),
                cls=f"vibe-packet-triage-badge {decision.severity}",
            ),
            cls="vibe-packet-triage-card-heading",
        ),
        P(decision.instruction, cls="vibe-packet-triage-guidance"),
        P(t("batch.packet_decision_no_exact_value"), cls="vibe-packet-source-fallback")
        if not any(item.value for item in decision.evidence) and decision.kind == "enter_value"
        else None,
        P(
            t("batch.packet_decision_searched_roles").format(
                roles=", ".join(decision.searched_document_roles)
            ),
            cls="vibe-packet-triage-guidance",
        )
        if decision.searched_document_roles
        else None,
        Div(*controls, cls="vibe-packet-decision-options") if controls else None,
        Div(source_control, cls="vibe-packet-decision-actions") if source_control else None,
        cls="vibe-packet-workspace-triage-card vibe-packet-decision-card",
        data_packet_decision=decision.decision_id,
        data_packet_decision_issue_ids=",".join(decision.issue_ids),
    )


def _packet_review_decision_source_control(
    surface: PacketReviewSurface,
    decision: PacketReviewDecision,
) -> object | None:
    """Render source navigation only when its exact in-workspace page exists."""

    source = next(
        (
            evidence.source
            for evidence in decision.evidence
            if evidence.source.page_number is not None
            and _surface_has_source_page(surface, evidence.source)
        ),
        None,
    )
    if source is None:
        return None
    return A(
        f"↗ {t('batch.packet_workspace_open_source')}",
        href=source.href,
        cls="vibe-packet-triage-source-action",
        data_document_id=source.document_id,
        data_page_number=str(source.page_number),
        data_field_key=source.field_key,
        data_source_navigation="true",
        data_source_focus_target=(
            f"source-{_fragment(source.document_id)}-page-{source.page_number}"
        ),
        onclick="return window.focusPacketReviewSource ? window.focusPacketReviewSource(this) : false",
    )


def _surface_has_source_page(surface: PacketReviewSurface, source: SourceLink) -> bool:
    """Return whether the current source viewer renders the cited page."""

    for document in surface.documents:
        if document.document_id != source.document_id:
            continue
        pages = document.pages or tuple(page for page, _ in document.page_text) or (1,)
        return source.page_number in pages
    return False


def _packet_review_decision_evidence_link(evidence: PacketReviewDecisionEvidence) -> object:
    """Render an in-workspace link to the cited evidence page."""

    source = evidence.source
    return A(
        t("batch.packet_decision_source_metadata").format(
            document=evidence.document_label,
            page=source.page_number or 1,
        ),
        href=source.href,
        cls="vibe-packet-source-link",
        data_document_id=source.document_id,
        data_page_number=str(source.page_number or ""),
        data_field_key=source.field_key,
        data_source_navigation="true",
        data_source_excerpt=source.excerpt,
        data_source_focus_target=f"source-{_fragment(source.document_id)}-page-{source.page_number or 1}",
        onclick="return window.focusPacketReviewSource ? window.focusPacketReviewSource(this) : true",
    )


def _packet_review_decision_history(
    history: tuple[PacketReviewDecisionHistory, ...],
) -> object | None:
    """Render resolved decisions as a collapsed, audit-friendly summary."""

    if not history:
        return None
    return Details(
        Summary(
            t("batch.packet_decision_history").format(count=len(history)),
            cls="vibe-packet-decision-history-title",
        ),
        Ul(
            *(
                Li(
                    " · ".join(
                        part
                        for part in (
                            item.field_label,
                            item.action_label,
                            item.source_label,
                            item.resolved_at,
                        )
                        if part
                    ),
                    data_packet_decision_history_item=item.decision_id,
                )
                for item in history
            ),
            cls="vibe-packet-decision-history-list",
        ),
        cls="vibe-packet-decision-history",
        data_packet_decision_history="true",
    )


def _approval_triage_card(item: ReviewApprovalBlocker) -> object:
    """Render one reviewer-facing approval issue without exposing raw diagnostics."""

    localized = localize_review_issue(item.issue_id)
    return Article(
        Div(
            Div(
                Small(
                    review_issue_field_label(item.field_key),
                    cls="vibe-packet-triage-kicker",
                ),
                H3(
                    Span(
                        f"{t_strict('batch.review_issue_consequence_label')}: ",
                        cls="visually-hidden",
                    ),
                    localized.consequence,
                    cls="vibe-packet-triage-heading",
                ),
            ),
            Span(
                t(
                    "batch.packet_workspace_blocking"
                    if item.severity == "blocking"
                    else "batch.packet_workspace_review"
                ),
                cls=f"vibe-packet-triage-badge {item.severity}",
            ),
            cls="vibe-packet-triage-card-heading",
        ),
        P(
            Span(
                f"{t_strict('batch.review_issue_action_label')}: ",
                cls="visually-hidden",
            ),
            item.suggested_action or localized.action,
            cls="vibe-packet-triage-guidance",
        ),
        A(
            f"↗ {t('batch.packet_workspace_open_source')}",
            href=item.focus_href,
            cls="vibe-packet-triage-source-action",
            aria_label=t("batch.packet_approval_focus_action"),
            data_approval_focus_target=item.field_key or ",".join(item.affected_ids),
        ),
        cls="vibe-packet-workspace-triage-card",
        data_approval_blocker=item.issue_id,
        id=f"review-issue-{_fragment(item.issue_id)}",
    )


def _promoted_facts_panel(surface: PacketReviewSurface, *, hidden: bool) -> object:
    """Render all promoted header facts in one compact semantic table."""

    confirmable_facts = tuple(
        fact
        for fact in surface.header_facts
        if fact.state != "confirmed" and bool(fact.value)
    )
    return Section(
        Div(
            Div(
                H3(t("batch.packet_workspace_facts_title"), cls="vibe-packet-section-title"),
                Span(str(len(surface.header_facts)), cls="vibe-packet-section-count"),
                cls="d-flex align-items-center gap-2",
            ),
            Form(
                Hidden(name="expected_revision", value=str(surface.revision)),
                Hidden(name="fact_count", value=str(len(confirmable_facts))),
                Button(
                    f"✓ {t('batch.packet_workspace_confirm_all')}",
                    type="submit",
                    cls="vibe-packet-confirm-all",
                ),
                hx_post=f"/batch/packet-review/{surface.packet_id}/confirm-facts",
                hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
                hx_swap="outerHTML",
                cls="vibe-packet-confirm-all-form",
            )
            if confirmable_facts
            else None,
            cls="vibe-packet-section-heading",
        ),
        Div(
            Table(
                Colgroup(
                    Col(cls="vibe-packet-facts-col-field"),
                    Col(cls="vibe-packet-facts-col-value"),
                    Col(cls="vibe-packet-facts-col-status"),
                    Col(cls="vibe-packet-facts-col-source"),
                    Col(cls="vibe-packet-facts-col-action"),
                ),
                Thead(
                    Tr(
                        Th(t("batch.packet_workspace_field"), scope="col"),
                        Th(t("batch.packet_workspace_value"), scope="col"),
                        Th(t("batch.packet_workspace_status"), scope="col"),
                        Th(t("batch.packet_workspace_source"), scope="col"),
                        Th(t("batch.packet_workspace_action"), scope="col"),
                    )
                ),
                Tbody(*(_header_fact_row(surface, fact) for fact in surface.header_facts)),
                cls="vibe-packet-facts-table",
                id="packet-facts-table",
            ),
            cls="vibe-packet-table-wrap",
        )
        if surface.header_facts
        else _empty("No promoted header facts are available."),
        _customs_output_variance_section(surface.customs_output_variances)
        if surface.customs_output_variances
        else None,
        data_review_panel="facts",
        hidden=hidden,
        cls="vibe-packet-workspace-panel",
        aria_label=t("batch.packet_workspace_facts_title"),
    )


def _header_fact_row(surface: PacketReviewSurface, fact: ReviewFact) -> object:
    """Render one compact fact row with an in-place audited correction control."""

    source = fact.sources[0] if fact.sources else None
    state_label = t(f"batch.packet_fact_state_{fact.state}")
    return Tr(
        Th(fact.label, scope="row", cls="vibe-packet-fact-field"),
        Td(
            Span(
                fact.value or "Not provided",
                cls="vibe-packet-fact-value",
                title=fact.value or "Not provided",
                tabindex="0",
            ),
            Span("Calculated", cls="vibe-packet-origin-note")
            if fact.value_origin == "calculated"
            else None,
        ),
        Td(
            Span(state_label, cls=f"vibe-packet-fact-status {fact.state}"),
            Small(
                f"{fact.confidence:.0%}",
                cls="vibe-packet-fact-confidence",
                aria_label=f"Confidence {fact.confidence:.0%}",
            )
            if fact.confidence is not None
            else None,
        ),
        Td(
            _fact_source_anchor(source)
            if source is not None
            else Span(
                t("batch.packet_workspace_no_source"),
                cls="vibe-packet-no-source",
                title="No source anchor",
            ),
        ),
        Td(
            Form(
                Hidden(name="expected_revision", value=str(surface.revision)),
                Hidden(name="command_type", value=ReviewCommandType.CORRECT_FACT.value),
                Hidden(name="target_id", value=fact.field_key),
                Hidden(name="after_value", value=fact.value),
                Hidden(name="reason", value="Reviewer confirmed the extracted value."),
                Button(
                    Span("✓", aria_hidden="true"),
                    Span(
                        t("batch.packet_workspace_confirm_value"),
                        cls="visually-hidden",
                    ),
                    type="submit",
                    cls="vibe-packet-inline-confirm",
                    title=t("batch.packet_workspace_confirm_value"),
                    aria_label=t("batch.packet_workspace_confirm_value"),
                ),
                hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
                hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
                hx_swap="outerHTML",
                cls="vibe-packet-fact-confirm-form",
            )
            if fact.state != "confirmed" and bool(fact.value)
            else None,
            Details(
                Summary(
                    f"✎ {t('batch.packet_workspace_edit')}",
                    cls="vibe-packet-fact-edit-trigger",
                ),
                Form(
                    Hidden(name="expected_revision", value=str(surface.revision)),
                    Hidden(name="command_type", value=ReviewCommandType.CORRECT_FACT.value),
                    Hidden(name="target_id", value=fact.field_key),
                    Label(
                        fact.label,
                        Input(name="after_value", value=fact.value, required=True, cls="form-control"),
                    ),
                    Label(
                        t("batch.packet_workspace_reason"),
                        Input(name="reason", required=True, cls="form-control"),
                    ),
                    Button(
                        t("batch.packet_workspace_save"),
                        type="submit",
                        cls="vibe-packet-inline-save",
                    ),
                    hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
                    hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
                    hx_swap="outerHTML",
                    cls="vibe-packet-fact-edit-form",
                ),
                cls="vibe-packet-fact-edit",
            )
        ),
        cls="vibe-packet-fact-row",
        data_fact_row=fact.field_key,
        data_field_key=fact.field_key,
        data_evidence_state=fact.state,
        data_value_origin=fact.value_origin,
        onclick=(
            "if(event.target.closest('a,button,summary,input'))return;"
            "window.selectPacketReviewFactRow(this)"
        ),
    )


def _fact_source_anchor(source: SourceLink) -> object:
    """Render a compact source link retaining exact navigation metadata."""

    return A(
        t("batch.packet_workspace_source_reference").format(
            document=_source_document_label(source),
            page=source.page_number or 1,
        ),
        href=source.href,
        cls="vibe-packet-source-link",
        data_document_id=source.document_id,
        data_page_number=str(source.page_number or ""),
        data_field_key=source.field_key,
        data_character_span=(
            f"{source.character_span[0]}:{source.character_span[1]}"
            if source.character_span
            else ""
        ),
        data_polygon=str(source.polygon or ""),
        data_table_id=source.table_id or "",
        data_row_number=str(source.row_number or ""),
        data_line_number=str(source.line_number or ""),
        data_source_navigation="true",
        data_source_excerpt=source.excerpt,
        data_source_focus_target=f"source-{_fragment(source.document_id)}-page-{source.page_number or 1}",
        onclick="return window.focusPacketReviewSource ? window.focusPacketReviewSource(this) : true",
    )


def _source_document_label(source: SourceLink) -> str:
    """Return a human label without exposing generated document identifiers."""

    document_label = source.document_label.strip()
    if document_label:
        filename_match = re.search(
            r"\(([^()]+\.pdf)(?:,\s*(?:стр\.?|p\.?|page)\s*\d+)?\)",
            document_label,
            re.IGNORECASE,
        )
        if filename_match:
            return filename_match.group(1).strip()
        return re.sub(
            r"#pages?=\d+(?:-\d+)?$",
            "",
            document_label,
            flags=re.IGNORECASE,
        ).strip()
    parts = source.document_id.split("-")
    if len(parts) >= 2 and parts[0].casefold() == "file" and parts[1].isdigit():
        return t("batch.packet_workspace_source_document_number").format(number=parts[1])
    return source.document_id


def _line_review_panel(
    surface: PacketReviewSurface,
    *,
    shown_rows: Sequence[ReviewRow],
    row_page: int,
    row_pages: int,
    document_page: int,
    hidden: bool,
) -> object:
    """Render only reviewer-facing invoice lines in the line-items tab."""

    return Section(
        Section(
            H3("Invoice lines", cls="vibe-packet-section-title"),
            Div(
                Table(
                    Thead(
                        Tr(
                            Th("Line", scope="col"),
                            Th("Values", scope="col"),
                            Th("Review", scope="col"),
                        )
                    ),
                    Tbody(*(_row(item, surface) for item in shown_rows)),
                    cls="table table-sm align-middle vibe-review-secondary-table",
                ),
                cls="vibe-packet-table-wrap",
            )
            if shown_rows
            else _empty("No invoice rows were promoted. This is not confirmation that the invoice is empty."),
            _pager(surface.packet_id, "row_page", row_page, row_pages, document_page),
            cls="vibe-packet-subsection",
            aria_label="Invoice review grid",
            id="invoice-review-grid",
        ),
        Section(
            H3("Invoice transaction relationships", cls="vibe-packet-section-title"),
            *(_invoice_relationship_card(surface, item) for item in surface.invoice_relationships),
            cls="vibe-packet-subsection",
        )
        if surface.invoice_relationships
        else None,
        Section(
            H3("Charge allocations", cls="vibe-packet-section-title"),
            *(_charge_allocation_card(surface, item) for item in surface.charge_allocations),
            cls="vibe-packet-subsection",
        )
        if surface.charge_allocations
        else None,
        data_review_panel="lines",
        hidden=hidden,
        cls="vibe-packet-workspace-panel",
        aria_label=t("batch.packet_workspace_tab_lines"),
    )


def _source_viewer_panel(
    surface: PacketReviewSurface,
    *,
    shown_documents: Sequence[ReviewDocument],
    document_page: int,
    document_pages: int,
    row_page: int,
) -> object:
    """Render the fixed source context panel and bounded immutable OCR pages."""

    active_document = shown_documents[0] if shown_documents else None
    active_page = (active_document.pages or (1,))[0] if active_document else 1
    total_pages = len(active_document.pages or (1,)) if active_document else 1
    toolbar = (
        t("batch.packet_workspace_source_toolbar").format(
            document=active_document.title or active_document.document_id,
            page=active_page,
            total=total_pages,
        )
        if active_document
        else t("batch.packet_workspace_source_title")
    )
    return Aside(
        Div(
            Strong(toolbar, cls="vibe-packet-source-toolbar-title"),
            Small(
                active_document.role.replace("_", " ") if active_document else "",
                cls="vibe-packet-source-toolbar-meta",
            ),
            cls="vibe-packet-source-toolbar",
        ),
        Div(
            *(
                _document_card(document, show_title=index > 0)
                for index, document in enumerate(shown_documents)
            ),
            _empty("No page layout is available; text anchors are shown where present.")
            if not shown_documents
            else None,
            cls="vibe-packet-source-scroll",
        ),
        _pager(surface.packet_id, "document_page", document_page, document_pages, row_page),
        cls="vibe-packet-source-panel",
        data_review_workspace_right="true",
        aria_label=t("batch.packet_workspace_source_title"),
    )


def _packet_approval_control(surface: PacketReviewSurface):
    """Render the exact approval as the workspace's persistent primary action."""

    if surface.is_approved:
        return Div(
            Button(
                f"✓ {t('batch.packet_workspace_approved').format(revision=surface.revision)}",
                type="button",
                cls="vibe-packet-primary-action approved",
                disabled=True,
                aria_disabled="true",
            ),
            A(
                f"{t('batch.packet_workspace_continue_to_decisions')} →",
                href=f"/batch/review/{surface.packet_id}",
                cls="vibe-packet-primary-action",
            ),
            data_packet_approval_state="approved",
        )
    blocker_count = len(surface.blocker_ids)
    disabled_hint = t(
        "batch.packet_workspace_resolve_blockers"
        if blocker_count == 1
        else "batch.packet_workspace_resolve_blockers_plural"
    ).format(count=blocker_count)
    hint_id = f"packet-approval-hint-{_fragment(surface.packet_id)}"
    return Form(
        Hidden(name="expected_revision", value=str(surface.revision)),
        Hidden(name="command_type", value=ReviewCommandType.APPROVE_DOMAIN.value),
        Hidden(name="target_id", value="packet"),
        Hidden(name="reason", value=f"Approve exact packet revision {surface.revision}"),
        Span(
            disabled_hint if not surface.can_approve else "",
            id=hint_id,
            cls="visually-hidden",
        ),
        Button(
            f"{t('batch.packet_workspace_approve')} →",
            type="submit",
            cls="vibe-packet-primary-action",
            disabled=not surface.can_approve,
            aria_disabled=str(not surface.can_approve).lower(),
            aria_describedby=hint_id if not surface.can_approve else None,
            aria_label=f"Approve exact revision {surface.revision}",
            title=disabled_hint if not surface.can_approve else None,
        ),
        hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
        hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
        hx_swap="outerHTML",
        cls="vibe-packet-approval-form",
    )


def _customs_output_variance_section(
    variances: tuple[CustomsOutputVariance, ...],
):
    """Render advisory prepared-output variances without promotion controls."""

    return Section(
        H3("Prior customs output comparison", cls="h5"),
        P(
            "Prepared declarations and calculations are advisory only. "
            "They do not replace current primary-source evidence.",
            cls="text-body-secondary",
        ),
        Div(
            Table(
                Thead(
                    Tr(
                        Th("Field", scope="col"),
                        Th("Source evidence", scope="col"),
                        Th("Prior expert output (advisory)", scope="col"),
                        Th("System result", scope="col"),
                        Th("Variance", scope="col"),
                    )
                ),
                Tbody(
                    *(
                        Tr(
                            Th(item.label, scope="row"),
                            Td(item.source_value),
                            Td(item.prior_value),
                            Td(item.system_value),
                            Td(item.status),
                            data_prior_selectable="false",
                            data_variance_field=item.field_key.value,
                        )
                        for item in variances
                    )
                ),
                cls="table table-sm align-middle mb-0",
            ),
            cls="table-responsive",
        ),
        cls="card card-body mb-3",
        aria_label="Prior customs output comparison",
    )


def _fact_card(fact: ReviewFact):
    badge = {"confirmed": "success", "ambiguous": "warning", "missing": "secondary"}[fact.state]
    links = tuple(
        A(
            t("batch.packet_workspace_source_reference").format(
                document=_source_document_label(source),
                page=source.page_number or 1,
            ),
            href=source.href,
            cls="source-link me-2",
            data_document_id=source.document_id,
            data_page_number=str(source.page_number or ""),
            data_field_key=source.field_key,
            data_character_span=(
                f"{source.character_span[0]}:{source.character_span[1]}" if source.character_span else ""
            ),
            data_polygon=str(source.polygon or ""),
            data_table_id=source.table_id or "",
            data_row_number=str(source.row_number or ""),
            data_line_number=str(source.line_number or ""),
            data_source_navigation="true",
            data_source_excerpt=source.excerpt,
            data_source_focus_target=f"source-{_fragment(source.document_id)}-page-{source.page_number or 1}",
            onclick="return window.focusPacketReviewSource ? window.focusPacketReviewSource(this) : true",
        )
        for source in fact.sources
    )
    return Article(
        Div(
            Strong(fact.label),
            Span(fact.state, cls=f"badge text-bg-{badge}"),
            Span("Calculated", cls="badge text-bg-info") if fact.value_origin == "calculated" else "",
            cls="d-flex gap-2",
        ),
        P(fact.value or "Not provided", cls="mb-1"),
        Small(f"Confidence {fact.confidence:.0%}", cls="text-body-secondary d-block")
        if fact.confidence is not None
        else "",
        Div(*links, cls="small") if links else Small("No source anchor", cls="text-danger"),
        cls="border rounded p-2 mb-2",
        data_field_key=fact.field_key,
        data_evidence_state=fact.state,
        data_value_origin=fact.value_origin,
    )


def _header_fact_card(surface: PacketReviewSurface, fact: ReviewFact):
    """Render a promoted fact with an audited structured correction control."""

    return Div(
        _fact_card(fact),
        Details(
            Summary("Correct value", cls="btn btn-sm btn-outline-secondary"),
            Form(
                Hidden(name="expected_revision", value=str(surface.revision)),
                Hidden(name="command_type", value=ReviewCommandType.CORRECT_FACT.value),
                Hidden(name="target_id", value=fact.field_key),
                Label(
                    fact.label,
                    Input(name="after_value", value=fact.value, required=True, cls="form-control"),
                ),
                Label("Reason", Input(name="reason", required=True, cls="form-control")),
                Button("Save correction", type="submit", cls="btn btn-sm btn-primary mt-2"),
                hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
                hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
                hx_swap="outerHTML",
                cls="mt-2",
            ),
        ),
        cls="mb-2",
    )


def _row(row: ReviewRow, surface: PacketReviewSurface):
    return Tr(
        Th(row.line_id, scope="row"),
        Td(*(_fact_card(fact) for fact in row.values)),
        Td(
            Span(row.warning, cls="text-warning-emphasis") if row.warning else Span("No row warnings"),
            _correction_form(surface, row),
        ),
        id=f"line-{_fragment(row.line_id)}",
        data_review_row=row.line_id,
    )


def _candidate_row(candidate: ReviewCandidateRow, surface: PacketReviewSurface):
    state_class = {
        "candidate": "secondary",
        "promoted": "success",
        "corrected": "warning",
        "rejected": "danger",
    }[candidate.review_state]
    return Tr(
        Td(
            Strong(candidate.source_row_id),
            Small(
                f"Sequence {candidate.source_sequence or 'unknown'}",
                cls="text-body-secondary d-block",
            ),
        ),
        Td(*(_fact_card(fact) for fact in candidate.values)),
        Td(
            Span(candidate.review_state, cls=f"badge text-bg-{state_class} me-1"),
            Small(candidate.source_kind, cls="d-block"),
            Small(candidate.strategy_name, cls="text-body-secondary d-block"),
            Small(f"Confidence {candidate.confidence:.0%}", cls="text-body-secondary d-block"),
        ),
        Td(
            Ul(*(Li(item) for item in candidate.coverage_issues), cls="small mb-1")
            if candidate.coverage_issues
            else Small("No candidate-specific coverage issue."),
            Ul(*(Li(item) for item in candidate.alternatives), cls="small mb-0") if candidate.alternatives else "",
        ),
        Td(
            _candidate_action_form(
                surface,
                candidate,
                ReviewCommandType.PROMOTE_CANDIDATE,
                "Promote reviewed row",
                "btn btn-sm btn-primary mb-1",
            ),
            _candidate_action_form(
                surface,
                candidate,
                ReviewCommandType.REJECT_CANDIDATE,
                "Reject candidate",
                "btn btn-sm btn-outline-danger mb-1",
            ),
            Details(
                Summary("Correct or restructure", cls="btn btn-sm btn-outline-secondary"),
                *(_candidate_field_action(surface, candidate, fact) for fact in candidate.values),
                Form(
                    Hidden(name="expected_revision", value=str(surface.revision)),
                    Hidden(name="command_type", value=ReviewCommandType.SPLIT_CANDIDATE.value),
                    Hidden(name="target_id", value=candidate.candidate_id),
                    Label("First row", Input(name="split_description_1", required=True, cls="form-control")),
                    Label("Second row", Input(name="split_description_2", required=True, cls="form-control")),
                    Label("Reason", Input(name="reason", required=True, cls="form-control")),
                    Button("Split candidate", type="submit", cls="btn btn-sm btn-outline-primary mt-2"),
                    hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
                    hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
                    hx_swap="outerHTML",
                    cls="border-top pt-2 mt-2",
                ),
            ),
        ),
        data_candidate_id=candidate.candidate_id,
        data_candidate_state=candidate.review_state,
    )


def _candidate_action_form(
    surface: PacketReviewSurface,
    candidate: ReviewCandidateRow,
    command_type: ReviewCommandType,
    label: str,
    button_class: str,
):
    return Form(
        Hidden(name="expected_revision", value=str(surface.revision)),
        Hidden(name="command_type", value=command_type.value),
        Hidden(name="target_id", value=candidate.candidate_id),
        Label("Reason", Input(name="reason", required=True, cls="form-control form-control-sm mb-1")),
        Button(label, type="submit", cls=button_class),
        hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
        hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
        hx_swap="outerHTML",
        cls="mb-2",
    )


def _candidate_field_action(
    surface: PacketReviewSurface,
    candidate: ReviewCandidateRow,
    fact: ReviewFact,
):
    return Form(
        Hidden(name="expected_revision", value=str(surface.revision)),
        Hidden(name="target_id", value=candidate.candidate_id),
        Hidden(name="field_key", value=fact.field_key),
        Hidden(name="after_value", value=fact.value),
        Small(fact.label, cls="d-block mt-2"),
        Button(
            "Accept field",
            type="submit",
            name="command_type",
            value=ReviewCommandType.ACCEPT_CANDIDATE_FIELD.value,
            cls="btn btn-sm btn-outline-primary me-1",
        ),
        Button(
            "Mark not found",
            type="submit",
            name="command_type",
            value=ReviewCommandType.MARK_NOT_FOUND.value,
            cls="btn btn-sm btn-outline-secondary",
        ),
        Label("Override", Input(name="override_value", cls="form-control form-control-sm mt-1")),
        Label("Reason", Input(name="reason", required=True, cls="form-control form-control-sm mt-1")),
        Button(
            "Save field correction",
            type="submit",
            name="command_type",
            value=ReviewCommandType.EDIT_CANDIDATE_FIELD.value,
            cls="btn btn-sm btn-outline-warning mt-1",
        ),
        hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
        hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
        hx_swap="outerHTML",
        cls="border-top pt-1",
    )


def _manual_candidate_controls(surface: PacketReviewSurface):
    return Details(
        Summary("Add or join reviewed rows", cls="btn btn-sm btn-outline-secondary mt-2"),
        Form(
            Hidden(name="expected_revision", value=str(surface.revision)),
            Hidden(name="command_type", value=ReviewCommandType.ADD_GOODS_ROW.value),
            Hidden(name="manual_entry", value="true"),
            Label("New row ID", Input(name="target_id", required=True, cls="form-control")),
            Label("Description", Input(name="description", required=True, cls="form-control")),
            *_goods_row_inputs(),
            Label("Reason", Input(name="reason", required=True, cls="form-control")),
            Button("Add missing reviewed row", type="submit", cls="btn btn-sm btn-outline-primary mt-2"),
            hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
            hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
            hx_swap="outerHTML",
            cls="mt-2",
        ),
        Form(
            Hidden(name="expected_revision", value=str(surface.revision)),
            Hidden(name="command_type", value=ReviewCommandType.JOIN_ROW_FRAGMENTS.value),
            Hidden(name="manual_entry", value="true"),
            Label("First fragment ID", Input(name="target_id", required=True, cls="form-control")),
            Label("Other fragment IDs", Input(name="related_target_ids", required=True, cls="form-control")),
            Label("Joined row ID", Input(name="joined_row_id", required=True, cls="form-control")),
            Label("Description", Input(name="description", required=True, cls="form-control")),
            Label("Reason", Input(name="reason", required=True, cls="form-control")),
            Button("Join row fragments", type="submit", cls="btn btn-sm btn-outline-primary mt-2"),
            hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
            hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
            hx_swap="outerHTML",
            cls="border-top pt-2 mt-2",
        ),
    )


def _correction_form(surface: PacketReviewSurface, row: ReviewRow):
    description = _row_field_value(row, "description")
    return Details(
        Summary("Edit row", cls="btn btn-sm btn-outline-secondary mt-2"),
        Div(
            onclick="this.closest('details').removeAttribute('open')",
            cls="vibe-packet-row-edit-backdrop",
            aria_hidden="true",
        ),
        Form(
            Div(
                H3("Edit invoice line", cls="vibe-packet-section-title"),
                Button(
                    "×",
                    type="button",
                    cls="vibe-packet-row-edit-close",
                    aria_label="Close invoice line editor",
                    onclick="this.closest('details').removeAttribute('open')",
                ),
                cls="vibe-packet-row-edit-heading",
            ),
            Hidden(name="expected_revision", value=str(surface.revision)),
            Hidden(name="command_type", value=ReviewCommandType.EDIT_GOODS_ROW.value),
            Hidden(name="target_id", value=row.line_id),
            Label("Description", Input(name="description", value=description, cls="form-control")),
            *_goods_row_inputs(row),
            Label("Reason", Input(name="reason", required=True, cls="form-control")),
            Button("Save invoice line", type="submit", cls="btn btn-primary mt-2"),
            hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
            hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
            hx_swap="outerHTML",
            cls="vibe-packet-row-edit-panel",
        ),
        cls="vibe-packet-row-edit",
    )


def _goods_row_inputs(row: ReviewRow | None = None) -> tuple[object, ...]:
    """Return the complete editable declaration-row field set."""

    return (
        Label("Quantity", Input(name="quantity", value=_row_field_value(row, "quantity"), cls="form-control")),
        Label("Unit", Input(name="unit", value=_row_field_value(row, "unit"), cls="form-control")),
        Label(
            "Unit price",
            Input(name="unit_price", value=_row_field_value(row, "unit_price"), cls="form-control"),
        ),
        Label(
            "Line value",
            Input(name="line_value", value=_row_field_value(row, "line_value"), cls="form-control"),
        ),
        Label(
            "Currency",
            Input(
                name="currency",
                value=_row_field_value(row, "currency"),
                maxlength="3",
                cls="form-control text-uppercase",
            ),
        ),
        Label(
            "Origin country",
            Input(name="origin_country", value=_row_field_value(row, "origin_country"), cls="form-control"),
        ),
    )


def _row_field_value(row: ReviewRow | None, suffix: str) -> str:
    """Return one displayed row value by its stable field suffix."""

    if row is None:
        return ""
    return next(
        (
            fact.value
            for fact in row.values
            if fact.field_key == suffix or fact.field_key.endswith(f".{suffix}")
        ),
        "",
    )


def _invoice_relationship_card(
    surface: PacketReviewSurface,
    relationship: ReviewInvoiceRelationship,
):
    options = (
        ("same_transaction", "Same transaction"),
        ("credit_debit_relation", "Credit/debit relation"),
        ("independent_invoice", "Independent invoice"),
    )
    return Article(
        Strong(f"{relationship.source_entity_id} ↔ {relationship.target_entity_id}"),
        P(
            f"Current: {relationship.relationship} · {relationship.decision}",
            cls="small text-body-secondary mb-2",
        ),
        Form(
            Hidden(name="expected_revision", value=str(surface.revision)),
            Hidden(name="command_type", value=ReviewCommandType.SET_INVOICE_RELATIONSHIP.value),
            Hidden(name="target_id", value=relationship.link_id),
            Label(
                "Review reason",
                Input(name="reason", required=True, cls="form-control form-control-sm mb-2"),
            ),
            Div(
                *(
                    Button(
                        label,
                        type="submit",
                        name="after_value",
                        value=value,
                        cls=(
                            "btn btn-sm btn-primary"
                            if relationship.relationship == value
                            else "btn btn-sm btn-outline-secondary"
                        ),
                    )
                    for value, label in options
                ),
                cls="d-flex flex-wrap gap-2",
            ),
            hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
            hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
            hx_swap="outerHTML",
        ),
        cls="border rounded p-2 mb-2",
        data_invoice_relationship_link=relationship.link_id,
    )


def _charge_allocation_card(
    surface: PacketReviewSurface,
    allocation: ReviewChargeAllocation,
):
    return Article(
        Strong(f"{allocation.field_key} · {allocation.charge_entity_id}"),
        P(
            f"Source amount: {allocation.source_amount} · {allocation.review_reason}",
            cls="small text-body-secondary mb-2",
        ),
        Ul(
            *(Li(f"{candidate.target_entity_id}: {candidate.amount}") for candidate in allocation.candidates),
            cls="small",
        ),
        Form(
            Hidden(name="expected_revision", value=str(surface.revision)),
            Hidden(name="command_type", value=ReviewCommandType.APPROVE_ALLOCATION.value),
            Hidden(name="target_id", value=allocation.charge_entity_id),
            Label(
                "Review reason",
                Input(name="reason", required=True, cls="form-control form-control-sm mb-2"),
            ),
            Button("Approve exact allocation", type="submit", cls="btn btn-sm btn-primary"),
            hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
            hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
            hx_swap="outerHTML",
        ),
        cls="border rounded p-2 mb-2",
        data_charge_allocation=allocation.charge_entity_id,
    )


def _document_card(document: ReviewDocument, *, show_title: bool = True):
    pages = document.pages or (1,)
    text_by_page = dict(document.page_text)
    return Article(
        Div(
            Strong(document.title or document.document_id) if show_title else None,
            Small(
                f"{document.role.replace('_', ' ')} · {document.extraction_state}",
                cls="vibe-packet-document-meta",
            ),
            cls="vibe-packet-document-heading",
        ),
        *(
            Div(
                Span(f"Page {page}", cls="vibe-packet-page-label"),
                P(
                    text_by_page.get(
                        page,
                        t("batch.packet_workspace_source_text_unavailable"),
                    ),
                    cls="vibe-packet-page-text",
                ),
                A(
                    t("batch.packet_workspace_open_source_document"),
                    href=document.source_href,
                    cls="btn btn-sm btn-outline-primary mt-2",
                )
                if page not in text_by_page and document.source_href
                else None,
                id=f"source-{_fragment(document.document_id)}-page-{page}",
                tabindex="-1",
                cls="vibe-packet-source-page",
                data_source_page=str(page),
                data_source_document_id=document.document_id,
            )
            for page in pages
        ),
        cls="vibe-packet-document-card",
    )


def _workspace_interaction_script() -> object:
    """Install small deterministic interactions for tabs and selected fact rows."""

    return Script(
        """
document.body.classList.add('packet-review-open');
window.setPacketReviewTab = function(button, name) {
    var root = button && button.closest('.vibe-packet-review-root');
    if (!root) return;
    root.querySelectorAll('[data-review-tab]').forEach(function(tab) {
        var active = tab.getAttribute('data-review-tab') === name;
        tab.classList.toggle('is-active', active);
        tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    root.querySelectorAll('[data-review-panel]').forEach(function(panel) {
        panel.hidden = panel.getAttribute('data-review-panel') !== name;
    });
};
window.selectPacketReviewFactRow = function(row) {
    if (!row) return;
    var table = row.closest('.vibe-packet-facts-table');
    if (table) table.querySelectorAll('[data-fact-row].is-selected').forEach(function(item) {
        item.classList.remove('is-selected');
    });
    row.classList.add('is-selected');
};
window.resolvePacketReviewDecision = function(button) {
    if (!button) return;
    var card = button.closest('[data-packet-decision]');
    if (!card) return;
    var correction = card.querySelector('[data-packet-decision-correction]');
    if (correction) {
        correction.open = true;
        var input = correction.querySelector('input:not([type="hidden"])');
        if (input) input.focus();
        correction.scrollIntoView({ behavior: 'smooth', block: 'center' });
        return;
    }
    var firstChoice = card.querySelector('.vibe-packet-decision-options button, .vibe-packet-decision-options a');
    if (firstChoice) {
        firstChoice.focus();
        firstChoice.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
};
"""
    )


def _source_navigation_script() -> object:
    """Focus the exact source page and matching text excerpt when available."""

    return Script(
        """
window.focusPacketReviewSource = window.focusPacketReviewSource || function(link) {
    if (!link) return true;
    var targetId = link.getAttribute('data-source-focus-target') || '';
    var target = targetId ? document.getElementById(targetId) : null;
    if (!target) return true;
    document.querySelectorAll('[data-source-page].source-reference-focus').forEach(function(page) {
        page.classList.remove('source-reference-focus');
        page.removeAttribute('data-active-polygon');
    });
    target.classList.add('source-reference-focus');
    var root = link.closest('.vibe-packet-review-root');
    if (root) {
        root.querySelectorAll('[data-fact-row].is-selected').forEach(function(row) {
            row.classList.remove('is-selected');
        });
        var factRow = link.closest('[data-fact-row]');
        if (factRow) factRow.classList.add('is-selected');
    }
    var polygon = link.getAttribute('data-polygon') || '';
    if (polygon) target.setAttribute('data-active-polygon', polygon);
    target.focus({ preventScroll: true });
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    var excerpt = link.getAttribute('data-source-excerpt') || '';
    if (excerpt) {
        var walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT);
        var node = null;
        while ((node = walker.nextNode())) {
            var start = String(node.nodeValue || '').indexOf(excerpt);
            if (start < 0) continue;
            var range = document.createRange();
            range.setStart(node, start);
            range.setEnd(node, start + excerpt.length);
            var selection = window.getSelection();
            if (selection) { selection.removeAllRanges(); selection.addRange(range); }
            break;
        }
    }
    return false;
};
"""
    )


def _metric(label: str, value: int):
    return Div(Strong(str(value), cls="d-block fs-5"), Small(label), cls="col-6 col-md-3")


def _empty(message: str):
    return P(message, cls="text-body-secondary fst-italic", role="status")


def _list_panel(title: str, labels: Sequence[str], empty: str):
    return Section(
        H3(title, cls="h5"),
        Ul(*(Li(label) for label in labels), cls="mb-0") if labels else _empty(empty),
        cls="card card-body",
    )


def _pager(packet_id: str, key: str, current: int, pages: int, other: int):
    if pages <= 1:
        return ""
    other_key = "document_page" if key == "row_page" else "row_page"
    links = []
    for page in range(1, pages + 1):
        query = f"{key}={page}&{other_key}={other}"
        links.append(
            A(
                str(page),
                href=f"/batch/packet-review/{packet_id}/surface?{query}",
                hx_get=f"/batch/packet-review/{packet_id}/surface?{query}",
                hx_target=f"#packet-review-surface-{_fragment(packet_id)}",
                hx_swap="outerHTML",
                aria_current="page" if page == current else None,
                cls="btn btn-sm btn-primary" if page == current else "btn btn-sm btn-outline-secondary",
            )
        )
    return Div(*links, cls="btn-group", role="navigation", aria_label=f"{key} pagination")


def _page(items: Sequence[object], requested: int, size: int):
    pages = max(1, (len(items) + size - 1) // size)
    current = min(max(1, requested), pages)
    start = (current - 1) * size
    return current, items[start : start + size], pages


def _fragment(value: str) -> str:
    return "".join(character if character.isalnum() or character in "-_" else "-" for character in value)
