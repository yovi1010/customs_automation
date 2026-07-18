"""Source-grounded, bounded packet-review work surface."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from fasthtml.common import (
    H2,
    H3,
    A,
    Article,
    Aside,
    Button,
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
    review_issue_document_label,
    review_issue_field_label,
)
from customs_assistant.batch.document_intelligence.models import CustomsOutputVariance  # noqa: TC001
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_summary import (
    review_issue_error_class,
    stable_packet_review_issue_code,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_ROWS_PER_PAGE = 50
MAX_DOCUMENTS_PER_PAGE = 20
MAX_AUDIT_EVENTS = 50


class _SurfaceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceLink(_SurfaceModel):
    """Exact reviewer navigation target for a promoted value."""

    document_id: str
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
    message: str
    suggested_action: str = ""
    field_key: str = ""
    affected_ids: tuple[str, ...] = ()
    focus_href: str = "#invoice-review-grid"
    override_allowed: bool = False


class PacketReviewSurface(_SurfaceModel):
    """UI-only projection over immutable packet review contracts."""

    packet_id: str
    revision: int = Field(ge=0)
    snapshot_id: str
    snapshot_sha256: str
    readiness: str
    approval_blockers: tuple[ReviewApprovalBlocker, ...] = ()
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
            self.readiness in {"ready", "ready_for_declaration"}
            and not self.approval_blockers
            and not self.blocker_ids
            and not self.stale_domains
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
    """Render a deterministic accessible review partial with bounded collections."""

    row_page, shown_rows, row_pages = _page(surface.rows, row_page, MAX_ROWS_PER_PAGE)
    document_page, shown_documents, document_pages = _page(surface.documents, document_page, MAX_DOCUMENTS_PER_PAGE)
    candidate_page, shown_candidates, candidate_pages = _page(
        surface.candidate_rows,
        candidate_page,
        MAX_ROWS_PER_PAGE,
    )
    status_class = {
        "blocked": "text-bg-danger",
        "needs_review": "text-bg-warning",
        "ready": "text-bg-success",
        "ready_for_declaration": "text-bg-success",
    }.get(surface.readiness, "text-bg-secondary")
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
    if surface.stale_domains:
        notices.append(
            Div(
                Strong("Downstream results are stale."),
                " Rerun required: " + ", ".join(surface.stale_domains) + ".",
                cls="alert alert-warning",
                role="status",
                data_stale_domains=",".join(surface.stale_domains),
            )
        )
    if error:
        notices.append(Div(error, cls="alert alert-danger", role="alert"))

    return Div(
        _source_navigation_script(),
        *notices,
        Section(
            Div(
                Div(
                    H2("Packet review", cls="h4 mb-1"),
                    P(
                        f"Packet {surface.packet_id} · exact revision {surface.revision}",
                        cls="text-body-secondary mb-0",
                    ),
                ),
                Span(surface.readiness.replace("_", " "), cls=f"badge {status_class}"),
                cls="d-flex justify-content-between align-items-start gap-3",
            ),
            Div(
                _metric("Documents", len(surface.documents)),
                _metric("Rows", len(surface.rows)),
                _metric(t("batch.packet_approval_blockers"), len(surface.approval_blockers)),
                _metric("Review items", len(surface.review_issue_ids)),
                cls="row g-2 mt-2",
            ),
            cls="card card-body mb-3",
            aria_label="Packet summary",
        ),
        Section(
            H3("Domain readiness", cls="h5"),
            Div(*(Span(item, cls="badge text-bg-light me-1") for item in surface.domain_statuses))
            if surface.domain_statuses
            else _empty("Domain checks have not been run for this revision."),
            cls="card card-body mb-3",
            aria_label="Domain readiness",
        ),
        _customs_output_variance_section(surface.customs_output_variances) if surface.customs_output_variances else "",
        Div(
            Section(
                H3("Promoted packet facts", cls="h5"),
                *(_fact_card(fact) for fact in surface.header_facts),
                _empty("No promoted header facts are available.") if not surface.header_facts else "",
                cls="card card-body",
                aria_label="Promoted packet facts",
            ),
            Aside(
                H3("Source viewer", cls="h5"),
                *(_document_card(document) for document in shown_documents),
                _empty("No page layout is available; text anchors are shown where present.")
                if not shown_documents
                else "",
                _pager(surface.packet_id, "document_page", document_page, document_pages, row_page),
                cls="card card-body",
                aria_label="Source documents",
            ),
            cls="row row-cols-1 row-cols-xl-2 g-3 mb-3",
        ),
        Section(
            H3("Candidate invoice rows", cls="h5"),
            P(
                "Machine candidates are not reviewed declaration rows. Promote, correct, or reject them against the exact source.",
                cls="text-body-secondary",
            ),
            Div(
                Table(
                    Thead(
                        Tr(
                            Th("Source row", scope="col"),
                            Th("Candidate values", scope="col"),
                            Th("Extraction", scope="col"),
                            Th("Checks", scope="col"),
                            Th("Reviewer actions", scope="col"),
                        )
                    ),
                    Tbody(*(_candidate_row(item, surface) for item in shown_candidates)),
                    cls="table table-sm align-middle",
                ),
                cls="table-responsive",
            )
            if shown_candidates
            else _empty(
                "No extraction candidates are available. This is not confirmation that the invoice contains no goods rows."
            ),
            _pager(
                surface.packet_id,
                "candidate_page",
                candidate_page,
                candidate_pages,
                row_page,
            ),
            _manual_candidate_controls(surface),
            cls="card card-body mb-3",
            aria_label="Extraction candidate review grid",
        ),
        Section(
            H3("Invoice lines", cls="h5"),
            Div(
                Table(
                    Thead(Tr(Th("Line", scope="col"), Th("Values", scope="col"), Th("Review", scope="col"))),
                    Tbody(*(_row(item, surface) for item in shown_rows)),
                    cls="table table-sm align-middle",
                ),
                cls="table-responsive",
            )
            if shown_rows
            else _empty("No invoice rows were promoted. This is not confirmation that the invoice is empty."),
            _pager(surface.packet_id, "row_page", row_page, row_pages, document_page),
            cls="card card-body mb-3",
            aria_label="Invoice review grid",
            id="invoice-review-grid",
        ),
        Div(
            _list_panel("Conflicts and links", surface.conflict_labels, "No conflicts or ambiguous links."),
            _list_panel("Audit history", surface.audit_labels[-MAX_AUDIT_EVENTS:], "No review commands yet."),
            cls="row row-cols-1 row-cols-lg-2 g-3 mb-3",
        ),
        Section(
            H3("Invoice transaction relationships", cls="h5"),
            *(_invoice_relationship_card(surface, item) for item in surface.invoice_relationships),
            _empty("No possible duplicate, credit/debit, or independent invoice relationships were found.")
            if not surface.invoice_relationships
            else "",
            cls="card card-body mb-3",
            aria_label="Invoice transaction relationships",
        ),
        Section(
            H3("Charge allocations", cls="h5"),
            *(_charge_allocation_card(surface, item) for item in surface.charge_allocations),
            _empty("No charge allocation proposals are awaiting review.") if not surface.charge_allocations else "",
            cls="card card-body mb-3",
            aria_label="Charge allocation review",
        ),
        Section(
            H3(t("batch.packet_approval_gate"), cls="h5"),
            P(
                t("batch.packet_approval_not_checked"),
                cls="alert alert-warning mb-2",
                role="status",
            )
            if surface.readiness == "not_checked"
            else "",
            Ul(
                *(
                    Li(
                        Strong(
                            f"{t_strict('batch.review_issue_consequence_label')}: "
                            f"{localize_review_issue(item.issue_id).consequence}"
                        ),
                        Small(
                            f"{t_strict('batch.review_issue_document_label')}: "
                            f"{review_issue_document_label('')} | "
                            f"{t_strict('batch.review_issue_field_label')}: "
                            f"{review_issue_field_label(item.field_key)} | "
                            f"{t_strict('batch.review_issue_action_label')}: "
                            f"{localize_review_issue(item.issue_id).action}",
                            cls="d-block text-body-secondary",
                        ),
                        Details(
                            Summary(t_strict("batch.review_issue_audit_details")),
                            Small(
                                f"{t_strict('batch.review_issue_code_label')}: "
                                f"{stable_packet_review_issue_code(item.issue_id)} | "
                                f"{t_strict('batch.review_issue_error_class_label')}: "
                                f"{review_issue_error_class(item.issue_id)}"
                            ),
                        ),
                        A(
                            t("batch.packet_approval_focus_action"),
                            href=item.focus_href,
                            cls="btn btn-sm btn-outline-secondary mt-1",
                            data_approval_focus_target=item.field_key or ",".join(item.affected_ids),
                        ),
                        data_approval_blocker=item.issue_id,
                    )
                    for item in surface.approval_blockers
                )
            )
            if surface.approval_blockers
            else P(t("batch.packet_approval_checks_passed"), cls="text-success"),
            cls="card card-body mb-3",
            aria_label=t("batch.packet_approval_gate"),
            data_approval_blocker_count=str(len(surface.approval_blockers)),
        ),
        Form(
            Hidden(name="expected_revision", value=str(surface.revision)),
            Hidden(name="command_type", value=ReviewCommandType.APPROVE_DOMAIN.value),
            Hidden(name="target_id", value="packet"),
            Hidden(name="reason", value=f"Approve exact packet revision {surface.revision}"),
            Button(
                f"Approve exact revision {surface.revision}",
                type="submit",
                cls="btn btn-primary",
                disabled=not surface.can_approve,
                aria_disabled=str(not surface.can_approve).lower(),
            ),
            Small(
                " " + t("batch.packet_approval_resolve_blockers")
                if not surface.can_approve
                else " " + t("batch.packet_approval_hash_bound"),
                cls="text-body-secondary ms-2",
            ),
            hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
            hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
            hx_swap="outerHTML",
        ),
        id=f"packet-review-surface-{_fragment(surface.packet_id)}",
        data_revision=str(surface.revision),
        data_snapshot_sha256=surface.snapshot_sha256,
        cls="container-fluid py-3",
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
            f"{source.document_id}, page {source.page_number or 'unknown'}",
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


def _row(row: ReviewRow, surface: PacketReviewSurface):
    return Tr(
        Th(row.line_id, scope="row"),
        Td(*(_fact_card(fact) for fact in row.values)),
        Td(
            Span(row.warning, cls="text-warning-emphasis") if row.warning else Span("No row warnings"),
            _correction_form(surface, row),
        ),
        id=f"line-{_fragment(row.line_id)}",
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
    description = next((fact.value for fact in row.values if fact.field_key.endswith("description")), "")
    return Details(
        Summary("Edit row", cls="btn btn-sm btn-outline-secondary mt-2"),
        Form(
            Hidden(name="expected_revision", value=str(surface.revision)),
            Hidden(name="command_type", value=ReviewCommandType.EDIT_GOODS_ROW.value),
            Hidden(name="target_id", value=row.line_id),
            Label("Description", Input(name="description", value=description, cls="form-control")),
            Label("Reason", Input(name="reason", required=True, cls="form-control")),
            Button("Save review command", type="submit", cls="btn btn-sm btn-primary mt-2"),
            hx_post=f"/batch/packet-review/{surface.packet_id}/commands",
            hx_target=f"#packet-review-surface-{_fragment(surface.packet_id)}",
            hx_swap="outerHTML",
            cls="mt-2",
        ),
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


def _document_card(document: ReviewDocument):
    pages = document.pages or (1,)
    text_by_page = dict(document.page_text)
    return Article(
        Strong(document.title or document.document_id),
        P(f"{document.role} · {document.extraction_state}", cls="small text-body-secondary"),
        Div(
            *(
                Div(
                    Span(f"Page {page}", cls="badge text-bg-light me-1"),
                    P(text_by_page.get(page, "Layout text unavailable."), cls="small mt-2 mb-0 text-break"),
                    id=f"source-{_fragment(document.document_id)}-page-{page}",
                    tabindex="-1",
                    cls="border-top py-2",
                    data_source_page=str(page),
                    data_source_document_id=document.document_id,
                )
                for page in pages
            ),
        ),
        cls="border rounded p-2 mb-2",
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
