from fasthtml.common import *
from app.i18n import t
from customs_assistant.batch.models import (
    BatchJob,
    ProcessedLineItem,
    ItemStatus,
    ConfidenceLevel,
    JobStatus,
)

# Bootstrap Helper Components
Card = lambda *c, **kwargs: Div(
    *c,
    cls=f"card {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)
CardHeader = lambda *c, **kwargs: Div(
    *c,
    cls=f"card-header {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)
CardBody = lambda *c, **kwargs: Div(
    *c,
    cls=f"card-body {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)

# Database for batch files
db = database("data/batch_files.db")
batch_files = db.t.batch_files
if batch_files not in db.t:
    batch_files.create(id=int, filename=str, content=bytes, is_primary=bool, pk="id")


def WorkflowHeader(active_step="upload"):
    steps = [
        ("upload", "Upload Docs"),
        ("verify", "OCR Verify"),
        ("review", "Result Review"),
    ]
    step_elements = []
    for i, (key, label) in enumerate(steps):
        is_active = key == active_step
        dot_cls = "vibe-step-dot-active" if is_active else "vibe-step-dot-pending"
        text_cls = "vibe-step-text-active" if is_active else "vibe-step-text-pending"

        step_elements.append(
            Div(
                Span(str(i + 1), cls=f"vibe-step-num {dot_cls}"),
                Span(label, cls=f"vibe-step-label {text_cls}"),
                cls="d-flex align-items-center gap-2",
            )
        )
        if i < len(steps) - 1:
            step_elements.append(Div(cls="vibe-step-line"))

    return Div(
        Div(
            A(
                I(cls="bi bi-arrow-left me-2"),
                t("chat.back"),
                href="/",
                cls="vibe-back-link",
            ),
            cls="me-5",
        ),
        Div(*step_elements, cls="vibe-stepper"),
        id="workflow-header",
        hx_swap_oob="true",
        cls="d-flex align-items-center mb-8",
    )


def get_file_icon(filename: str) -> str:
    ext = filename.split(".")[-1].lower() if "." in filename else ""
    icons = {
        "pdf": "bi bi-file-earmark-pdf",
        "xlsx": "bi bi-file-earmark-spreadsheet",
        "xls": "bi bi-file-earmark-spreadsheet",
        "csv": "bi bi-file-earmark-text",
        "png": "bi bi-file-earmark-image",
        "jpg": "bi bi-file-earmark-image",
        "jpeg": "bi bi-file-earmark-image",
        "gif": "bi bi-file-earmark-image",
        "webp": "bi bi-file-earmark-image",
    }
    return icons.get(ext, "bi bi-file-earmark")


def ConfidenceSummary(items):
    high = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "high"
        or (isinstance(i, dict) and i.get("classification_confidence") == "high")
    )
    medium = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "medium"
        or (isinstance(i, dict) and i.get("classification_confidence") == "medium")
    )
    low = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "low"
        or (isinstance(i, dict) and i.get("classification_confidence") == "low")
    )
    total = len(items)

    return Div(
        Div(
            Span(
                I(cls="bi bi-check-circle me-1"),
                f"HIGH {high}",
                cls="summary-badge summary-high",
            ),
            Span(
                I(cls="bi bi-exclamation-triangle me-1"),
                f"MEDIUM {medium}",
                cls="summary-badge summary-medium",
            ),
            Span(
                I(cls="bi bi-x-circle me-1"),
                f"LOW {low}",
                cls="summary-badge summary-low",
            ),
            Span(f"NEEDS EDIT {total}", cls="summary-badge summary-edit"),
            cls="d-flex gap-2 flex-wrap",
        ),
        cls="d-flex align-items-center gap-3",
    )


def FlushAccordion(title: str, content_id: str, content, initially_open: bool = False):
    """A flush-style accordion (no outer border) for side panel use.

    Following DESIGN.md specs:
    - Flush style (no outer borders)
    - Muted labels (12px / Medium / Slate-500 / Uppercase)
    - Standard values (14px / Slate-700)
    """
    chevron = "bi-chevron-up" if initially_open else "bi-chevron-down"
    body_style = "" if initially_open else "display:none;"
    toggle_js = (
        f"var b=document.getElementById('{content_id}');"
        f"var i=this.querySelector('i');"
        f"if(b.style.display==='none'){{b.style.display='';i.classList.replace('bi-chevron-down','bi-chevron-up');}}"
        f"else{{b.style.display='none';i.classList.replace('bi-chevron-up','bi-chevron-down');}}"
    )
    return Div(
        Button(
            Span(title, style="font-size:0.8125rem; font-weight:600; color:#1E293B;"),
            I(cls=f"bi {chevron}", style="font-size:0.75rem; color:#94A3B8;"),
            type="button",
            onclick=toggle_js,
            style=(
                "width:100%; display:flex; justify-content:space-between; align-items:center;"
                "padding:0.75rem 0; background:transparent;"
                "border:none; border-bottom:1px solid #E2E8F0; cursor:pointer;"
                "outline:none; box-shadow:none;"
            ),
        ),
        Div(content, id=content_id, style=body_style),
        style="margin-bottom:1rem;",
    )


def _build_origin_assessment_accordion(item_data: dict) -> object:
    """Build the Origin Assessment accordion section for the side panel.

    Ticket 5: Displays origin-related data points following DESIGN.md specs:
    - Flush style accordion (no outer borders)
    - Muted labels (12px / Medium / Slate-500 / Uppercase)
    - Standard values (14px / Slate-700)

    Data points displayed:
    - Dispatching Country
    - Proof of Origin Presented
    - Agreement Conditions Met (with visual indicator)
    """
    # Extract origin data from item
    dispatching_country = (
        item_data.get("dispatching_country") or item_data.get("origin_country") or "—"
    )
    proof_of_origin = (
        item_data.get("proof_of_origin")
        or item_data.get("origin_certificate_type")
        or "—"
    )
    agreement_conditions_met = item_data.get("agreement_conditions_met")
    preference_eligible = item_data.get("preference_eligible")

    # Build Agreement Conditions Met indicator
    if agreement_conditions_met is True or preference_eligible is True:
        conditions_indicator = Div(
            I(
                cls="bi bi-check-circle-fill",
                style="color:#166534; font-size:0.875rem; margin-right:0.5rem;",
            ),
            Span("Yes", style="font-size:0.875rem; color:#166534; font-weight:500;"),
            cls="d-flex align-items-center",
        )
    elif agreement_conditions_met is False or preference_eligible is False:
        conditions_indicator = Div(
            I(
                cls="bi bi-x-circle-fill",
                style="color:#991B1B; font-size:0.875rem; margin-right:0.5rem;",
            ),
            Span("No", style="font-size:0.875rem; color:#991B1B; font-weight:500;"),
            cls="d-flex align-items-center",
        )
    else:
        conditions_indicator = Div(
            I(
                cls="bi bi-question-circle-fill",
                style="color:#64748B; font-size:0.875rem; margin-right:0.5rem;",
            ),
            Span(
                "Unknown", style="font-size:0.875rem; color:#64748B; font-weight:500;"
            ),
            cls="d-flex align-items-center",
        )

    # Muted label style: 12px / Medium / Slate-500 / Uppercase
    label_style = "font-size:0.75rem; font-weight:500; color:#64748B; text-transform:uppercase; letter-spacing:0.025em; margin-bottom:0.25rem;"
    # Standard value style: 14px / Slate-700
    value_style = "font-size:0.875rem; color:#334155; font-weight:400;"

    # Build accordion content
    accordion_content = Div(
        # Dispatching Country
        Div(
            Div("Dispatching Country", style=label_style),
            Div(dispatching_country, style=value_style),
            style="margin-bottom:1rem;",
        ),
        # Proof of Origin Presented
        Div(
            Div("Proof of Origin Presented", style=label_style),
            Div(proof_of_origin, style=value_style),
            style="margin-bottom:1rem;",
        ),
        # Agreement Conditions Met
        Div(
            Div("Agreement Conditions Met", style=label_style),
            conditions_indicator,
            style="margin-bottom:0;",
        ),
        style="padding:1rem 0;",
    )

    return FlushAccordion(
        "Origin Assessment",
        "origin-assessment-accordion",
        accordion_content,
        initially_open=False,
    )


def ItemDetailPanel(
    job_id: str, idx: int, item, show_add_details: bool = False
) -> object:
    """Inline side panel for batch item details (replaces Bootstrap offcanvas).

    Args:
        job_id: The batch job ID
        idx: Index of the item in the job
        item: The item data
        show_add_details: Whether to show the chat input interface
    """
    d = (
        item
        if isinstance(item, dict)
        else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
    )

    # Determine confidence
    conf = d.get("classification_confidence", "medium")
    if hasattr(conf, "name"):
        conf = conf.name.lower()
    elif hasattr(conf, "value"):
        conf = conf.value.lower()

    # TARIC code formatting
    taric_code = d.get("taric_code", "N/A")
    taric_desc = d.get("description", "")

    # Build classification hierarchy
    hierarchy_items = []
    if taric_code and len(taric_code) >= 10:
        # Extract chapter, heading, subheading, CN code
        chapter = taric_code[:2]
        heading = taric_code[:4]
        subheading = taric_code[:6]
        cn_code = taric_code[:8]

        hierarchy_items = [
            ("Chapter", chapter, f"Chapter {chapter}"),
            ("Heading", heading, f"Heading {heading}"),
            ("Subheading", subheading, f"Subheading {subheading}"),
            ("CN Code", cn_code, f"CN Code {cn_code}"),
            ("TARIC Code", taric_code, f"TARIC Code {taric_code}"),
        ]

    # Clarification alert
    needs_clarification = conf in ("low", "medium")
    clarification_text = d.get(
        "clarification", d.get("clarification_needed", "Item requires review.")
    )

    # Valuation data
    invoice_value = d.get("invoice_value", 0)
    duty_rate = d.get("duty_rate", 0)
    duty_amount = d.get("duty_amount", 0)
    origin_country = d.get("origin_country", "N/A")

    # Reviewed status
    is_reviewed = d.get("status") == "reviewed" or d.get("reviewed_at") is not None

    # Resolved state (accepted as-is)
    is_resolved = d.get("resolution_status") == "resolved"

    return Div(
        Div(
            Div(
                H5(f"Item Details", cls="vibe-batch-detail-title"),
                Button(
                    I(cls="bi bi-x"),
                    cls="vibe-batch-detail-close",
                    hx_get="/batch/item/clear-detail",
                    hx_target="#detail-panel-container",
                ),
                cls="vibe-batch-detail-header",
            ),
            Div(
                # TARIC Hero
                Div(
                    Div(
                        Div(taric_code, cls="vibe-hero-text"),
                        Div(taric_desc, cls="text-sm text-slate-600 mt-1"),
                        cls="vibe-hero-box",
                    ),
                    cls="mb-4",
                )
                if taric_code != "N/A"
                else None,
                # Confidence Pill
                Div(
                    Div(
                        Span(
                            I(cls="bi bi-shield-check me-1"),
                            f"{conf.upper()} Confidence",
                            cls=f"vibe-conf-pill vibe-conf-{conf}",
                        ),
                        cls="mb-3",
                    )
                    if not is_reviewed
                    else None
                ),
                # Clarification Alert with Actions
                Div(
                    Div(
                        P(clarification_text, cls="mb-3"),
                        Div(
                            Button(
                                I(cls="bi bi-check-circle me-1"),
                                "Accept as-is",
                                cls="vibe-batch-action-btn vibe-batch-action-secondary",
                                hx_post=f"/batch/item/{job_id}/{idx}/accept",
                                hx_target="#detail-panel-container",
                            ),
                            Button(
                                I(cls="bi bi-plus-circle me-1"),
                                "Add Details",
                                cls="vibe-batch-action-btn vibe-batch-action-primary",
                                hx_post=f"/batch/item/{job_id}/{idx}/add-details",
                                hx_target="#detail-panel-container",
                            ),
                            cls="vibe-batch-clarification-actions",
                        ),
                        cls="vibe-batch-clarification-alert",
                    )
                    if needs_clarification
                    and not is_reviewed
                    and not is_resolved
                    and not show_add_details
                    else None
                ),
                # Add Details Chat Interface
                Div(
                    Div(
                        P(
                            "Provide additional details to clarify this item:",
                            cls="mb-2 text-sm font-medium text-slate-700",
                        ),
                        Textarea(
                            name="additional_details",
                            placeholder="Describe the product material, function, intended use, or any other relevant details...",
                            cls="vibe-batch-details-textarea",
                            rows="4",
                        ),
                        Div(
                            Button(
                                "Cancel",
                                cls="vibe-batch-action-btn vibe-batch-action-ghost",
                                hx_post=f"/batch/item/{job_id}/{idx}/detail",
                                hx_target="#detail-panel-container",
                            ),
                            Button(
                                I(cls="bi bi-check-circle me-1"),
                                "Submit",
                                cls="vibe-batch-action-btn vibe-batch-action-primary",
                                hx_post=f"/batch/item/{job_id}/{idx}/submit-details",
                                hx_target="#detail-panel-container",
                            ),
                            cls="vibe-batch-clarification-actions mt-3",
                        ),
                        cls="vibe-batch-add-details-form",
                    ),
                    cls="vibe-batch-clarification-alert vibe-batch-add-details-alert",
                )
                if needs_clarification
                and not is_reviewed
                and not is_resolved
                and show_add_details
                else None,
                # Resolved State (Accepted as-is)
                Div(
                    Div(
                        Div(
                            I(cls="bi bi-check-circle-fill me-2"),
                            Span("Resolved", cls="fw-semibold"),
                            cls="text-emerald-700 mb-2",
                        ),
                        P(
                            "This item has been accepted as-is.",
                            cls="text-sm text-slate-600 mb-0",
                        ),
                        cls="text-center py-3",
                    ),
                    cls="vibe-batch-resolved-alert",
                )
                if is_resolved
                else None,
                # Classification Hierarchy
                Div(
                    Div(
                        "Classification Hierarchy",
                        cls="vibe-batch-detail-section-title",
                    ),
                    Div(
                        *[
                            Div(
                                Div(level, cls="text-xs text-slate-500"),
                                Div(
                                    code,
                                    cls="text-sm font-mono font-semibold text-slate-900",
                                ),
                                Div(desc, cls="text-xs text-slate-600 mt-1"),
                                cls="mb-3 pl-4 border-l-2 border-slate-200",
                            )
                            for level, code, desc in hierarchy_items
                        ],
                        cls="vibe-batch-hierarchy",
                    ),
                    cls="vibe-batch-detail-section",
                )
                if hierarchy_items
                else None,
                # Valuation Summary
                Div(
                    Div("Valuation & Duty", cls="vibe-batch-detail-section-title"),
                    Div(
                        Div(
                            Div("Invoice Value", cls="vibe-batch-val-label"),
                            Div(f"€ {invoice_value}", cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        Div(
                            Div("Duty Rate", cls="vibe-batch-val-label"),
                            Div(f"{duty_rate}%", cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        Div(
                            Div("Duty Amount", cls="vibe-batch-val-label"),
                            Div(f"€ {duty_amount}", cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        Div(
                            Div("Origin Country", cls="vibe-batch-val-label"),
                            Div(origin_country, cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        cls="mt-2",
                    ),
                    cls="vibe-batch-detail-section",
                ),
                # Origin Assessment Accordion (Flush style - Ticket 5)
                _build_origin_assessment_accordion(d),
                # Reviewed Badge
                Div(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1"),
                        "Reviewed",
                        cls="vibe-batch-reviewed-badge",
                    ),
                    cls="mb-3",
                )
                if is_reviewed
                else None,
                # Actions
                Div(
                    Button(
                        I(cls="bi bi-check-circle me-1"),
                        "Mark as Reviewed",
                        cls="vibe-batch-action-btn vibe-batch-action-primary w-100",
                        hx_post=f"/batch/item/{job_id}/{idx}/review",
                        hx_target="#detail-panel-container",
                    )
                    if not is_reviewed
                    else None,
                    cls="mt-4",
                ),
                cls="vibe-batch-detail-body",
            ),
            cls="vibe-batch-detail-panel",
        ),
        id="detail-panel-container",
        hx_swap_oob="true",
    )


def SkeletonRow():
    """Generate a skeleton loader row for pending items."""
    return Tr(
        Td(Div(cls="table-skeleton-checkbox")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-md")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
        Td(Div(cls="table-skeleton-badge")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-sm")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-xs"), cls="text-end"),
        Td(Div(cls="table-skeleton-text table-skeleton-text-xs"), cls="text-end"),
        cls="skeleton-row",
    )


def ConfidencePill(conf, is_skeleton=False):
    """Generate confidence pill or skeleton."""
    if is_skeleton:
        return Span(cls="skeleton-badge")
    cls = (
        f"conf-pill conf-{conf}"
        if conf in ["high", "medium", "low"]
        else "badge bg-secondary"
    )
    return Span(conf.upper() if isinstance(conf, str) else "N/A", cls=cls)


def _build_review_rows(job_id: str, items: list, active_idx: int | None = None) -> list:
    """Build table row elements from items — skeleton for pending, real data for done."""
    rows = []
    for idx, item in enumerate(items):
        d = (
            item
            if isinstance(item, dict)
            else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
        )
        status = d.get("status", ItemStatus.PENDING)
        if hasattr(status, "value"):
            status = status.value
        elif hasattr(status, "name"):
            status = status.name

        if status in ["pending", ItemStatus.PENDING]:
            rows.append(
                Tr(
                    Td(Input(type="checkbox", cls="form-check-input", disabled=True)),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-lg"),
                        cls="text-truncate",
                        style="max-width: 250px;",
                    ),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-md")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
                    Td(Div(cls="table-skeleton-badge")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-sm")),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    cls="skeleton-row",
                )
            )
        else:
            conf = d.get("classification_confidence", "medium")
            if hasattr(conf, "name"):
                conf = conf.name.lower()
            elif hasattr(conf, "value"):
                conf = conf.value.lower()

            # Determine row classes based on active state
            row_cls = "review-table-row"
            if active_idx == idx:
                row_cls += " review-table-row-active"

            # Check if item is resolved (accepted as-is or details submitted)
            is_resolved = d.get("resolution_status") == "resolved"

            # Clarification column - muted when resolved
            clarification_val = d.get("clarification") or d.get("clarification_needed")
            if is_resolved:
                clarification_cell = Td(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1 text-emerald-600"),
                        Span("Resolved", cls="text-emerald-700 fw-medium"),
                        cls="d-flex align-items-center gap-1",
                    ),
                    cls="text-truncate",
                    style="max-width: 300px;",
                )
            elif clarification_val:
                clarification_cell = Td(
                    clarification_val,
                    cls="text-amber-600 text-truncate",
                    style="max-width: 300px; color: #d97706; font-size: 0.75rem;",
                )
            else:
                clarification_cell = Td(
                    "—", cls="text-truncate", style="max-width: 300px;"
                )

            rows.append(
                Tr(
                    Td(
                        Input(
                            type="checkbox",
                            cls="form-check-input review-table-checkbox",
                            onclick="event.stopPropagation(); toggleRowSelection(this)",
                        )
                    ),
                    Td(
                        d.get("description", ""),
                        cls="text-truncate",
                        style="max-width: 250px; font-weight: 500;",
                    ),
                    Td(
                        d.get("taric_code", ""),
                        style="font-family: monospace; color: #4b5563;",
                    ),
                    clarification_cell,
                    Td(ConfidencePill(conf)),
                    Td(d.get("origin_country") or "—"),
                    Td(str(d.get("invoice_value") or "—"), cls="text-end"),
                    Td(
                        str(d.get("duty_amount") or "—"),
                        cls="text-end",
                        style="font-weight: 600;",
                    ),
                    hx_get=f"/batch/item/{job_id}/{idx}/detail",
                    hx_target="#detail-panel-container",
                    cls=row_cls,
                )
            )
    return rows


def _build_progress_header(
    total: int,
    processed: int,
    is_complete: bool,
    progress_pct: int,
    oob: bool = False,
) -> object:
    """Build the progress header div, optionally marked for OOB swap."""
    if is_complete:
        status_icon = I(cls="bi bi-check-circle-fill me-1")
        status_text = "Processing Complete!"
        status_cls = "text-emerald-600 fw-medium small"
        bar_style = "width: 100%; height: 8px;"
        bar_cls = "progress-bar-fill success"
    else:
        status_icon = I(cls="bi bi-arrow-repeat me-1 spin")
        status_text = f"Processing {processed} of {total} documents..."
        status_cls = "text-blue-600 fw-medium small"
        bar_style = f"width: {progress_pct}%; height: 8px;"
        bar_cls = "progress-bar-fill animated"

    return Div(
        Div(
            H3(f"{total} docs to process", cls="h5 font-semibold mb-1"),
            Div(status_icon, status_text, cls=status_cls),
            cls="mb-3 d-flex justify-content-between align-items-center",
        ),
        Div(Div(cls=bar_cls, style=bar_style), cls="progress-bar-container w-100 mb-0"),
        cls="p-4 border-bottom bg-slate-50/50",
        id="review-table-header",
        hx_swap_oob="outerHTML:#review-table-header" if oob else None,
    )


def ReviewProgressOob(job_id: str, job) -> tuple:
    """Return OOB fragments that update only the header and tbody — no full page re-render."""
    items = job.items or []
    total = job.total_items or len(items)
    processed = getattr(job, "processed_items", 0) or 0
    is_complete = job.status == JobStatus.COMPLETE
    progress_pct = int((processed / max(total, 1)) * 100)

    header = _build_progress_header(
        total, processed, is_complete, progress_pct, oob=True
    )
    tbody = Tbody(
        *_build_review_rows(job_id, items),
        id="review-table-body",
        hx_swap_oob="outerHTML:#review-table-body",
    )

    if is_complete:
        # Stop polling; trigger a clean final load via the review endpoint
        poller = Div(
            id="progress-poller",
            hx_get=f"/batch/review/{job_id}",
            hx_trigger="load",
            hx_target="#batch-view",
            hx_swap="innerHTML",
            style="display:none",
        )
    else:
        poller = Div(
            id="progress-poller",
            hx_get=f"/batch/progress/{job_id}",
            hx_trigger="every 1s",
            hx_swap="outerHTML",
            style="display:none",
        )

    return poller, header, tbody


def ReviewTable(
    job_id: str,
    items: list,
    filter_mode: str = "all",
    is_progressive: bool = False,
    total_items: int | None = None,
    processed_items: int | None = None,
    active_idx: int | None = None,
) -> object:
    """Modern version of the review table with inline side panel layout."""
    total = total_items or len(items)
    processed = processed_items or sum(
        1
        for item in items
        if (
            item.get("status")
            if isinstance(item, dict)
            else getattr(item, "status", None)
        )
        in [
            "success",
            "warning",
            "error",
            ItemStatus.SUCCESS,
            ItemStatus.WARNING,
            ItemStatus.ERROR,
        ]
    )
    is_complete = processed >= total and not is_progressive
    progress_pct = int((processed / max(total, 1)) * 100)

    rows = _build_review_rows(job_id, items, active_idx=active_idx)

    poller = (
        Div(
            id="progress-poller",
            hx_get=f"/batch/progress/{job_id}",
            hx_trigger="every 1s",
            hx_swap="outerHTML",
            style="display:none",
        )
        if is_progressive
        else None
    )

    return Div(
        WorkflowHeader("review"),
        Div(
            _build_progress_header(total, processed, is_complete, progress_pct),
            # Header with progress — replaced inline for initial render only
            # Main layout: table + detail panel
            Div(
                Div(
                    # Summary header with export buttons
                    Div(
                        Div(
                            Span("Summary:", cls="small fw-bold text-slate-700 me-2"),
                            ConfidenceSummary(items)
                            if is_complete
                            else Div("Processing...", cls="text-slate-500 small"),
                            cls="d-flex align-items-center",
                        ),
                        Div(
                            A(
                                I(cls="bi bi-download me-1"),
                                "CSV",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/csv",
                                download=True,
                            )
                            if is_complete
                            else None,
                            A(
                                I(cls="bi bi-download me-1"),
                                "Excel",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/excel",
                                download=True,
                            )
                            if is_complete
                            else None,
                            A(
                                I(cls="bi bi-download me-1"),
                                "XML",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/xml",
                                download=True,
                            )
                            if is_complete
                            else None,
                            cls="d-flex gap-2",
                        ),
                        cls="d-flex justify-content-between align-items-center px-4 py-3 border-bottom",
                    ),
                    # Table
                    Div(
                        Table(
                            Thead(
                                Tr(
                                    Th(
                                        Input(
                                            type="checkbox",
                                            cls="form-check-input",
                                            id="select-all-checkbox",
                                            title="Select all rows",
                                        ),
                                        cls="w-10",
                                    ),
                                    Th("Description"),
                                    Th("TARIC"),
                                    Th("Clarification Needed"),
                                    Th("Conf."),
                                    Th("Origin"),
                                    Th("Value", cls="text-end"),
                                    Th("Duty €", cls="text-end"),
                                )
                            ),
                            Tbody(*rows, id="review-table-body"),
                            cls="review-table",
                        ),
                        cls="flex-1 overflow-auto",
                    ),
                    cls="vibe-batch-table-col",
                ),
                # Detail panel container (inline side panel)
                Div(id="detail-panel-container", cls="vibe-batch-detail-col"),
                cls="vibe-batch-review-layout",
            ),
            cls="review-table-card animate-in",
            id="review-table-container",
        ),
        poller,
        Script("""
            // Review Table checkbox selection handling
            function toggleRowSelection(checkbox) {
                const row = checkbox.closest('tr');
                if (row) {
                    row.classList.toggle('review-table-row-selected', checkbox.checked);
                }
            }

            // Handle "select all" checkbox
            document.addEventListener('change', function(e) {
                if (e.target && e.target.matches('thead input[type="checkbox"]')) {
                    const isChecked = e.target.checked;
                    const table = e.target.closest('table');
                    if (table) {
                        const rowCheckboxes = table.querySelectorAll('tbody input[type="checkbox"]');
                        rowCheckboxes.forEach(function(cb) {
                            if (!cb.disabled) {
                                cb.checked = isChecked;
                                toggleRowSelection(cb);
                            }
                        });
                    }
                }
            });
        """),
    )


def OcrTextPanel(ocr_text: str) -> object:
    """Right-panel OCR text content.

    Returned standalone by the tab-switch route so only this panel is swapped
    (no full-page blink).  Also used inline by OcrVerificationPanel on initial render.
    """
    return Div(
        Div(
            Span(
                I(cls="bi bi-file-text me-2"),
                "EXTRACTED TEXT",
                cls="fw-bold small text-slate-500",
            ),
            Div(
                I(cls="bi bi-pencil-square me-1"),
                Span("Click to edit", cls="small text-slate-500"),
                cls="d-flex align-items-center edit-indicator",
                id="edit-indicator",
            ),
            cls="extracted-text-header",
        ),
        # Formatted Markdown View — rendered but contenteditable
        Div(
            Div(
                Div(
                    id="ocr-markdown-preview",
                    cls="ocr-markdown-preview",
                    contenteditable="true",
                    spellcheck="false",
                ),
                # Hidden textarea carries the canonical text for form submission
                Textarea(
                    ocr_text,
                    name="ocr_text",
                    id="ocr-text-hidden",
                    style="display:none;",
                    aria_hidden="true",
                ),
                # Floating Save Button — only shown when focused/modified
                Button(
                    I(cls="bi bi-check-circle me-1"),
                    "Save Changes",
                    cls="ocr-save-btn",
                    id="ocr-save-btn",
                    type="button",
                ),
                cls="ocr-text-container",
                id="ocr-text-container",
            ),
            Script("""
(function() {
    var preview = document.getElementById('ocr-markdown-preview');
    var hidden  = document.getElementById('ocr-text-hidden');
    var container = document.getElementById('ocr-text-container');
    var saveBtn = document.getElementById('ocr-save-btn');
    var editIndicator = document.getElementById('edit-indicator');
    var hasChanges = false;

    function renderMd(source) {
        if (!preview) return;
        if (typeof marked !== 'undefined') {
            preview.innerHTML = marked.parse(source || '');
        } else {
            preview.style.whiteSpace = 'pre-wrap';
            preview.textContent = source || '';
        }
    }

    function init() {
        if (typeof marked !== 'undefined') {
            renderMd(hidden ? hidden.value : '');
        } else {
            window.addEventListener('load', function() { renderMd(hidden ? hidden.value : ''); });
        }
    }
    init();

    function showSaveUI() {
        if (container) container.classList.add('focused');
        if (saveBtn) saveBtn.classList.add('visible');
        if (editIndicator) editIndicator.classList.add('active');
    }

    function hideSaveUI() {
        if (container) container.classList.remove('focused');
        if (saveBtn) saveBtn.classList.remove('visible');
        if (editIndicator) editIndicator.classList.remove('active');
    }

    if (preview) {
        preview.addEventListener('focus', showSaveUI);
        preview.addEventListener('input', function() {
            hasChanges = true;
            if (hidden) hidden.value = preview.innerText;
            showSaveUI();
        });
        preview.addEventListener('blur', function() {
            // Keep UI visible if changes were made
            if (!hasChanges) hideSaveUI();
        });
    }

    if (saveBtn) {
        saveBtn.addEventListener('click', function() {
            // Visual feedback — in real implementation this would trigger HTMX swap
            saveBtn.classList.add('saving');
            setTimeout(function() {
                hasChanges = false;
                hideSaveUI();
                saveBtn.classList.remove('saving');
            }, 500);
        });
    }

    document.addEventListener('input', function(e) {
        if (e.target && e.target.id === 'ocr-text-raw') {
            if (hidden) hidden.value = e.target.value;
            renderMd(e.target.value);
            hasChanges = true;
            showSaveUI();
        }
    });
})();
"""),
            id="structured-view",
            style="display: flex; flex-direction: column; flex: 1;",
        ),
        # Raw View (editable textarea — full markdown source)
        Div(
            Div(
                Textarea(
                    ocr_text or "Loading extracted text...",
                    id="ocr-text-raw",
                    name="ocr_text_raw",
                    cls="extracted-text-area",
                ),
                # Floating Save Button for raw view
                Button(
                    I(cls="bi bi-check-circle me-1"),
                    "Save Changes",
                    cls="ocr-save-btn",
                    id="ocr-save-btn-raw",
                    type="button",
                ),
                cls="ocr-text-container",
                id="ocr-text-container-raw",
            ),
            Script("""
(function() {
    var rawTextarea = document.getElementById('ocr-text-raw');
    var container = document.getElementById('ocr-text-container-raw');
    var saveBtn = document.getElementById('ocr-save-btn-raw');
    var hidden = document.getElementById('ocr-text-hidden');
    var preview = document.getElementById('ocr-markdown-preview');
    var editIndicator = document.getElementById('edit-indicator');
    var hasChanges = false;

    function showSaveUI() {
        if (container) container.classList.add('focused');
        if (saveBtn) saveBtn.classList.add('visible');
        if (editIndicator) editIndicator.classList.add('active');
    }

    function hideSaveUI() {
        if (container) container.classList.remove('focused');
        if (saveBtn) saveBtn.classList.remove('visible');
        if (editIndicator) editIndicator.classList.remove('active');
    }

    if (rawTextarea) {
        rawTextarea.addEventListener('focus', showSaveUI);
        rawTextarea.addEventListener('input', function() {
            hasChanges = true;
            if (hidden) hidden.value = rawTextarea.value;
            if (preview && typeof marked !== 'undefined') {
                preview.innerHTML = marked.parse(rawTextarea.value);
            }
            showSaveUI();
        });
        rawTextarea.addEventListener('blur', function() {
            if (!hasChanges) hideSaveUI();
        });
    }

    if (saveBtn) {
        saveBtn.addEventListener('click', function() {
            saveBtn.classList.add('saving');
            setTimeout(function() {
                hasChanges = false;
                hideSaveUI();
                saveBtn.classList.remove('saving');
            }, 500);
        });
    }
})();
"""),
            id="raw-view",
            style="display: none; flex-direction: column; flex: 1;",
        ),
        cls="verification-right",
        id="verification-right",
    )


def OcrVerificationPanel(active_file_id: int, extracted_text: str = "") -> object:
    """Side-by-side verification panel with file tabs.

    PDF viewers for ALL files are pre-rendered (hidden) so tab switches are
    instant client-side show/hide — no full panel re-render, no blink.
    OCR text for non-active files is pre-warmed in the background so the
    right-panel HTMX swap is served from cache.
    """
    files = list(batch_files())
    if not files:
        return Div("No files to verify")

    # Build file tabs — onclick handles instant PDF switch in JS;
    # HTMX swaps only the right (OCR text) panel, not the whole page.
    tabs = []
    for idx, f in enumerate(files):
        is_active = f["id"] == active_file_id
        badge_cls = (
            "vibe-verify-tab-badge primary"
            if f["is_primary"]
            else "vibe-verify-tab-badge supporting"
        )
        badge_text = "Primary" if f["is_primary"] else "Supporting"

        tabs.append(
            Button(
                Span(f["filename"]),
                Span(badge_text, cls=badge_cls),
                onclick=f"switchVerifyTab({f['id']},{idx + 1},{len(files)})",
                # HTMX fires in parallel: swaps only the OCR text panel
                hx_get=f"/batch/verify/{f['id']}",
                hx_target="#verification-right",
                hx_swap="outerHTML",
                hx_trigger="click",
                cls=f"vibe-verify-tab{' active' if is_active else ''}",
                data_fid=str(f["id"]),
            )
        )

    # Get the active file
    active_file = next((f for f in files if f["id"] == active_file_id), files[0])

    # Build one PDF pane per file.  All are rendered into the DOM; non-active panes
    # are hidden via display:none and their PDF.js viewer is lazily initialised on
    # first show, avoiding any network round-trips when the user switches tabs.
    pdf_panes = []
    for f in files:
        is_active_pane = f["id"] == active_file_id
        fid = f["id"]
        ext = f["filename"].split(".")[-1].lower()
        pane_style = "" if is_active_pane else "display:none;"

        if ext == "pdf":
            pdf_url = f"/batch/file/{fid}/stream"
            pane = Div(
                Div(
                    Span(f["filename"], cls="pdf-viewer-filename"),
                    Div(
                        Button(
                            "‹",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="prev-page",
                            title="Previous page",
                        ),
                        Span("1", id=f"pdf-page-num-{fid}"),
                        Span(" / ", cls="text-slate-400 mx-1"),
                        Span("—", id=f"pdf-page-count-{fid}"),
                        Button(
                            "›",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="next-page",
                            title="Next page",
                        ),
                        cls="pdf-viewer-pagination",
                    ),
                    Div(
                        Button(
                            "−",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="zoom-out",
                        ),
                        Span("100%", id=f"pdf-zoom-level-{fid}", cls="pdf-zoom-level"),
                        Button(
                            "+",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="zoom-in",
                        ),
                        cls="pdf-zoom-controls",
                    ),
                    cls="pdf-viewer-toolbar",
                ),
                Div(
                    Div(
                        Canvas(id=f"pdf-canvas-{fid}"),
                        id=f"pdf-canvas-inner-{fid}",
                    ),
                    cls="pdf-canvas-container",
                    id=f"pdf-canvas-wrapper-{fid}",
                    data_pdf_zoom="1",
                ),
                Script(f"""
// Global viewer registry — survives HTMX swaps, one entry per file_id
window.__pdfViewers = window.__pdfViewers || {{}};

(function() {{
    var fid = {fid};
    var pdfUrl = '{pdf_url}';
    var currentPage = 1;
    var pdfDoc = null;
    var rendering = false;
    var dpr = window.devicePixelRatio || 1;
    // fitScale: scale that fits the full page in the viewer at 100% zoom
    var fitScale = 1.0;
    // zoomFactor: user zoom multiplier (1.0 = fit-to-screen)
    var zoomFactor = 1.0;

    function getScale() {{ return fitScale * zoomFactor; }}

    function updateZoomLabel() {{
        var el = document.getElementById('pdf-zoom-level-' + fid);
        if (el) el.textContent = Math.round(zoomFactor * 100) + '%';
    }}

    function renderPage(num) {{
        if (!pdfDoc) return;
        if (rendering) {{ setTimeout(function() {{ renderPage(num); }}, 50); return; }}
        rendering = true;
        pdfDoc.getPage(num).then(function(page) {{
            var canvas = document.getElementById('pdf-canvas-' + fid);
            if (!canvas) {{ rendering = false; return; }}
            var ctx = canvas.getContext('2d');
            // Render at display scale × dpr for crisp HiDPI output
            var scale = getScale() * dpr;
            var viewport = page.getViewport({{ scale: scale }});
            canvas.width = viewport.width;
            canvas.height = viewport.height;
            // CSS size = visual size (without dpr factor)
            canvas.style.width  = Math.round(viewport.width  / dpr) + 'px';
            canvas.style.height = Math.round(viewport.height / dpr) + 'px';
            page.render({{ canvasContext: ctx, viewport: viewport }}).promise.then(function() {{
                rendering = false;
                var numEl = document.getElementById('pdf-page-num-' + fid);
                if (numEl) numEl.textContent = num;
                updateZoomLabel();
            }}).catch(function() {{ rendering = false; }});
        }}).catch(function() {{ rendering = false; }});
    }}

    function initViewer() {{
        if (typeof pdfjsLib === 'undefined') {{ setTimeout(initViewer, 100); return; }}
        pdfjsLib.GlobalWorkerOptions.workerSrc =
            'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
        pdfjsLib.getDocument(pdfUrl).promise.then(function(pdf) {{
            pdfDoc = pdf;
            var pageCountEl = document.getElementById('pdf-page-count-' + fid);
            if (pageCountEl) pageCountEl.textContent = pdf.numPages;
            pdf.getPage(1).then(function(page) {{
                var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
                var cw = (wrapper && wrapper.clientWidth  > 0) ? wrapper.clientWidth  - 32 : 600;
                var ch = (wrapper && wrapper.clientHeight > 0) ? wrapper.clientHeight - 32 : 800;
                var natural = page.getViewport({{ scale: 1.0 }});
                // Fit the full page (both dimensions) in the visible pane
                fitScale = Math.min(cw / natural.width, ch / natural.height);
                fitScale = Math.max(fitScale, 0.1);
                renderPage(1);
            }}).catch(function() {{ renderPage(1); }});
        }}).catch(function(err) {{ console.error('PDF.js error:', err); }});
    }}

    // Register this viewer instance
    window.__pdfViewers[fid] = {{
        zoomIn:   function() {{ zoomFactor = Math.min(+(zoomFactor + 0.05).toFixed(2), 5.0); renderPage(currentPage); }},
        zoomOut:  function() {{ zoomFactor = Math.max(+(zoomFactor - 0.05).toFixed(2), 0.05); renderPage(currentPage); }},
        prevPage: function() {{ if (currentPage > 1) {{ currentPage--; renderPage(currentPage); }} }},
        nextPage: function() {{ if (pdfDoc && currentPage < pdfDoc.numPages) {{ currentPage++; renderPage(currentPage); }} }}
    }};

    // Active pane: defer via setTimeout(0) so the DOM is fully laid out before
    // PDF.js measures clientWidth/clientHeight and loads the document.
    // Inactive panes: lazy-init on first tab click (avoid sizing a display:none canvas).
    if ({"true" if is_active_pane else "false"}) {{
        setTimeout(function() {{ initViewer(); }}, 0);
    }} else {{
        window.__pdfLazyInits = window.__pdfLazyInits || {{}};
        window.__pdfLazyInits[{fid}] = function() {{ initViewer(); }};
    }}
}})();

// Single persistent delegation handler — registered once globally.
if (!window.__pdfClickHandlerRegistered) {{
    window.__pdfClickHandlerRegistered = true;
    document.addEventListener('click', function(e) {{
        var btn = e.target.closest('[data-action="zoom-in"],[data-action="zoom-out"],[data-action="prev-page"],[data-action="next-page"]');
        if (!btn) return;
        var fid = parseInt(btn.getAttribute('data-file-id'));
        var viewer = window.__pdfViewers && window.__pdfViewers[fid];
        if (!viewer) return;
        var action = btn.getAttribute('data-action');
        if (action === 'zoom-in') viewer.zoomIn();
        else if (action === 'zoom-out') viewer.zoomOut();
        else if (action === 'prev-page') viewer.prevPage();
        else if (action === 'next-page') viewer.nextPage();
    }}, false);
}}

// Drag-to-pan — registered once per file-id.
window.__pdfDragHandlers = window.__pdfDragHandlers || {{}};
if (!window.__pdfDragHandlers[{fid}]) {{
    window.__pdfDragHandlers[{fid}] = true;
    (function() {{
        var fid = {fid};
        var innerId = 'pdf-canvas-inner-' + fid;
        var isDragging = false;
        var dragStartX = 0, dragStartY = 0;
        var scrollLeftStart = 0, scrollTopStart = 0;

        document.addEventListener('mousedown', function(e) {{
            var el = e.target.closest('#' + innerId);
            if (!el) return;
            var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
            if (!wrapper) return;
            isDragging = true;
            dragStartX = e.clientX;
            dragStartY = e.clientY;
            scrollLeftStart = wrapper.scrollLeft;
            scrollTopStart = wrapper.scrollTop;
            e.preventDefault();
        }}, false);

        document.addEventListener('mousemove', function(e) {{
            if (!isDragging) return;
            var dx = dragStartX - e.clientX;
            var dy = dragStartY - e.clientY;
            var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
            if (wrapper) {{ wrapper.scrollLeft = scrollLeftStart + dx; wrapper.scrollTop = scrollTopStart + dy; }}
        }}, false);

        document.addEventListener('mouseup', function() {{ isDragging = false; }}, false);
        document.addEventListener('mouseleave', function() {{ isDragging = false; }}, false);
    }})();
}}
"""),
                cls="pdf-viewer-wrapper verify-pdf-pane",
                id=f"verify-pdf-pane-{fid}",
                style=pane_style,
            )
        else:
            pane = Div(
                Img(
                    src=f"/batch/file/{fid}/stream",
                    style="max-width: 100%; max-height: 100%; object-fit: contain;",
                ),
                cls="d-flex justify-content-center align-items-center h-100 verify-pdf-pane",
                id=f"verify-pdf-pane-{fid}",
                style=pane_style,
            )
        pdf_panes.append(pane)

    ocr_text = extracted_text or ""

    return Div(
        WorkflowHeader("verify"),
        Div(
            Div(
                Div(
                    H3("Verify Documents", cls="h5 font-semibold mb-0"),
                    Span(
                        f"{files.index(active_file) + 1}/{len(files)}",
                        cls="badge bg-indigo-100 text-primary ms-2 fw-bold",
                        id="verify-doc-counter",
                    ),
                    cls="d-flex align-items-center",
                ),
                Button(
                    I(cls="bi bi-check-circle me-2"),
                    "Confirm & Process",
                    hx_post=f"/batch/process/confirmed",
                    hx_target="#batch-view",
                    hx_include="[name='ocr_text']",
                    cls="vibe-btn-action fw-semibold",
                ),
                cls="verification-header",
            ),
            # File tabs
            Div(*tabs, cls="vibe-verify-tabs"),
            # Toolbar
            Div(
                Div(
                    Button(
                        "Side by Side",
                        cls="seg-btn active",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.removeProperty('display');r.style.removeProperty('display')})(this)",
                    ),
                    Button(
                        "Document Only",
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.removeProperty('display');r.style.setProperty('display','none','important')})(this)",
                    ),
                    Button(
                        "Text Only",
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.setProperty('display','none','important');r.style.removeProperty('display')})(this)",
                    ),
                    cls="segmented-control",
                ),
                Div(
                    Button(
                        "Formatted",
                        cls="seg-btn active",
                        onclick="(function(btn){document.getElementById('structured-view').style.display='';document.getElementById('raw-view').style.display='none';btn.parentNode.querySelectorAll('.seg-btn').forEach(b=>b.classList.remove('active'));btn.classList.add('active')})(this)",
                    ),
                    Button(
                        "Raw",
                        cls="seg-btn",
                        onclick="(function(btn){document.getElementById('structured-view').style.display='none';document.getElementById('raw-view').style.display='';btn.parentNode.querySelectorAll('.seg-btn').forEach(b=>b.classList.remove('active'));btn.classList.add('active')})(this)",
                    ),
                    cls="segmented-control ms-4",
                ),
                Div(
                    Span(
                        I(cls="bi bi-check-circle-fill me-1"),
                        "OCR Complete",
                        cls="badge bg-emerald-100 text-emerald-700",
                    ),
                    cls="ms-auto",
                ),
                cls="verification-toolbar",
            ),
            # Split View — left holds all pre-rendered PDF panes; JS shows/hides them
            # instantly on tab click. Only the right (OCR text) panel is swapped via HTMX.
            Div(
                Div(*pdf_panes, cls="verification-left", id="verification-left"),
                OcrTextPanel(ocr_text),
                cls="verification-split",
            ),
            cls="verification-container animate-in",
            id="verification-container",
        ),
        # Pre-warm the server-side OCR cache for non-active files in the background.
        Script(
            "(function(){var ids=["
            + ",".join(str(f["id"]) for f in files if f["id"] != active_file_id)
            + "];ids.forEach(function(id){fetch('/batch/verify/'+id,{priority:'low'}).catch(function(){})});})();"
        ),
        id="batch-view",
    )


def OcrLoadingContainer():
    """Loading container shown before OCR processing starts."""
    return Div(
        Div(
            Div(cls="vibe-batch-spinner"),
            H3("Running OCR...", cls="h4 font-semibold mb-2"),
            P("Extracting text from documents", cls="text-slate-500 mb-5"),
            Div(
                Div(cls="vibe-batch-progress-fill animated", style="width: 30%"),
                cls="vibe-batch-progress-track",
            ),
            # animate-in omitted — same flicker fix as UploadProgressContainer
            cls="vibe-batch-processing-card",
        ),
        id="upload-progress-container",
        hx_get="/batch/ocr/run",
        hx_trigger="every 1s",
        hx_swap="outerHTML",
    )


def UploadProgressContainer(
    job_id, progress=0, status_text="Starting...", completed=False, success=False
):
    """Vibe-styled processing screen with centered spinner and pulsing progress.

    When success=True: renders a green checkmark (Ticket 3.2) and auto-routes
    to the review table after 600 ms via HTMX load trigger.
    """
    if success:
        # Auto-route to the review table 600 ms after this element is inserted
        poll_attrs = {
            "hx_get": f"/batch/review/{job_id}",
            "hx_trigger": "load delay:600ms",
            "hx_target": "#batch-view",
            "hx_swap": "innerHTML",
        }
    elif not completed:
        poll_attrs = {
            "hx_get": f"/batch/status/{job_id}",
            "hx_trigger": "every 1s",
            "hx_swap": "outerHTML",
        }
    else:
        poll_attrs = {}

    # Icon: spinning circle while in-progress; static checkmark on success
    if success:
        icon = I(cls="bi bi-check-circle-fill vibe-batch-success-icon")
        title = "Complete!"
        title_style = "color: #166534;"
        fill_cls = "vibe-batch-progress-fill success"
        progress = 100
    else:
        icon = Div(cls="vibe-batch-spinner")
        title = "Processing documents..."
        title_style = ""
        fill_cls = (
            "vibe-batch-progress-fill animated"
            if not completed
            else "vibe-batch-progress-fill"
        )

    return Div(
        Div(
            icon,
            H3(title, cls="h4 font-semibold mb-2", style=title_style),
            P(status_text, cls="text-slate-500 mb-5"),
            Div(
                Div(cls=fill_cls, style=f"width: {progress}%"),
                cls="vibe-batch-progress-track",
            ),
            # animate-in intentionally omitted — it re-fires on every poll swap
            # and causes a visible flicker (Ticket 3.1).
            cls="vibe-batch-processing-card",
        ),
        id="upload-progress-container",
        **poll_attrs,
    )


def FileQueueItem(f):
    """Component for a single file in the queue."""
    icon = get_file_icon(f["filename"])
    is_primary = f["is_primary"]

    badge_cls = "file-badge-primary" if is_primary else "file-badge-supporting"
    badge_text = (
        t("upload.primary_invoice") if is_primary else t("upload.supporting_doc")
    )

    return Div(
        Div(
            Div(I(cls=icon), cls="file-icon"),
            Div(
                Div(f["filename"], cls="fw-medium text-slate-900 small"),
                Div(
                    Span(badge_text, cls=f"file-badge {badge_cls} me-2"),
                    Span("2.4 MB", cls="text-muted small"),
                    cls="d-flex align-items-center mt-1",
                ),
            ),
            cls="file-info",
        ),
        Div(
            Div(
                Button(
                    t("upload.set_primary"),
                    cls="file-set-primary-btn",
                    type="button",
                    hx_post=f"/batch/file/{f['id']}/primary",
                    hx_target="#file-queue-container",
                    hx_swap="outerHTML",
                ),
                cls="d-flex align-items-center",
            )
            if not is_primary
            else None,
            Button(
                I(cls="bi bi-x", style="font-size: 1rem;"),
                cls="file-delete-btn",
                type="button",
                hx_delete=f"/batch/file/{f['id']}/delete",
                hx_target="#file-queue-container",
                hx_swap="outerHTML",
            ),
            cls="d-flex align-items-center",
        ),
        cls="file-item",
        id=f"file-item-{f['id']}",
    )


def FileQueueList():
    """Component rendering the entire queue of uploaded files."""
    files = list(batch_files())
    submit_disabled = len(files) == 0

    if not files:
        return Div(id="file-queue-container")

    return Div(
        Div(
            Div(
                Div(
                    H4("Uploaded Files", cls="h6 font-bold mb-0 text-slate-900"),
                    Span(
                        f"1 invoice + {len(files) - 1} supporting doc(s)"
                        if len(files) > 1
                        else "1 invoice",
                        cls="small text-slate-500",
                    ),
                    cls="file-list-header",
                ),
                Div(*[FileQueueItem(f) for f in files], id="file-queue-list"),
                # Additional context
                Div(
                    Label(t("upload.add_context"), cls="upload-context-label"),
                    Textarea(
                        id="batch-context-input",
                        name="context",
                        placeholder="Add any specific instructions or context for these documents...",
                        cls="upload-context-textarea",
                        defaultValue="This is additional text plus multiple documents for extra usage",
                    ),
                    Div(
                        Button(
                            t("upload.start_processing"),
                            I(cls="bi bi-arrow-right ms-2"),
                            id="batch-submit-btn",
                            cls="vibe-btn-primary mt-4 ms-auto",
                            style="padding: 1rem 2.5rem; font-size: 1.125rem; width: auto !important;",
                            disabled=submit_disabled,
                            hx_post="/batch/process",
                            hx_target="#batch-view",
                        ),
                        cls="d-flex",
                    ),
                    cls="p-4 bg-slate-50/50 border-top mt-0",
                ),
                cls="file-list-card animate-in",
            ),
            cls="mt-4",
        ),
        id="file-queue-container",
    )


def UploadZone():
    """The main Drag & Drop style upload Form."""
    return Form(
        Input(
            type="file",
            name="files",
            id="file-input",
            multiple=True,
            cls="d-none",
            onchange="this.form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))",
        ),
        Div(
            Div(
                I(cls="bi bi-cloud-upload", style="font-size: 2rem;"),
                cls="upload-icon-wrapper",
            ),
            H3(t("upload.drag_drop"), cls="h5 font-bold mb-2 text-slate-900"),
            P(t("upload.supports_formats"), cls="text-slate-500 small mb-5"),
            Span(
                "Select Files",
                cls="vibe-btn-primary px-6 py-3",
                style="cursor: pointer;",
                onclick="event.stopPropagation(); document.getElementById('file-input').click()",
            ),
            cls="w-100 p-10 text-center",
        ),
        cls="upload-zone w-100 mb-0",
        style="cursor: pointer;",
        ondrop="event.preventDefault(); const files = event.dataTransfer.files; const input = document.getElementById('file-input'); input.files = files; input.dispatchEvent(new Event('change'));",
        ondragover="event.preventDefault(); this.classList.add('dragover');",
        ondragleave="event.preventDefault(); this.classList.remove('dragover');",
        onclick="event.stopPropagation(); document.getElementById('file-input').click()",
        hx_post="/batch/upload",
        hx_encoding="multipart/form-data",
        hx_target="#file-queue-container",
        hx_swap="outerHTML",
    )


def ProgressiveReviewTable(job_id: str, job: BatchJob) -> object:
    """Render the review table with progressive loading enabled.

    This immediately renders the table structure with skeleton rows for pending items,
    then polls for updates as items are processed.
    """
    total_items = job.total_items
    items = job.items if job.items else []

    # If no items yet, show skeleton placeholders based on extraction being in progress
    if not items:
        # Show generic skeleton rows while waiting for extraction
        skeleton_rows = [SkeletonRow() for _ in range(3)]
        return Div(
            WorkflowHeader("review"),
            Div(
                Div(
                    Div(
                        H3("Preparing documents...", cls="h5 font-semibold mb-1"),
                        Div(
                            Span(
                                I(cls="bi bi-arrow-repeat me-1 spin"),
                                "Extracting line items...",
                                cls="text-blue-600 fw-medium small",
                            )
                        ),
                        cls="mb-3 d-flex justify-content-between align-items-center",
                    ),
                    Div(
                        Div(
                            cls="progress-bar-fill animated",
                            style="width: 30%; height: 8px;",
                        ),
                        cls="progress-bar-container w-100 mb-0",
                    ),
                    cls="p-4 border-bottom bg-slate-50/50",
                    id="review-table-header",
                ),
                Div(
                    Div(
                        Div(
                            Span("Summary:", cls="small fw-bold text-slate-700 me-2"),
                            Span("Processing...", cls="text-slate-500 small"),
                            cls="d-flex align-items-center",
                        ),
                        cls="d-flex justify-content-between align-items-center px-4 py-3 border-bottom",
                    ),
                    Div(
                        Table(
                            Thead(
                                Tr(
                                    Th(
                                        Input(
                                            type="checkbox",
                                            cls="form-check-input",
                                            id="select-all-checkbox",
                                            title="Select all rows",
                                        ),
                                        cls="w-10",
                                    ),
                                    Th("Description"),
                                    Th("TARIC"),
                                    Th("Clarification Needed"),
                                    Th("Conf."),
                                    Th("Origin"),
                                    Th("Value", cls="text-end"),
                                    Th("Duty €", cls="text-end"),
                                )
                            ),
                            Tbody(*skeleton_rows, id="review-table-body"),
                            cls="review-table",
                        ),
                        cls="flex-1 overflow-auto",
                    ),
                    cls="vibe-batch-table-col",
                ),
                Div(id="detail-panel-container", cls="vibe-batch-detail-col"),
                cls="vibe-batch-review-layout",
                id="review-table-container",
            ),
            cls="review-table-card animate-in",
            # Poll for initial items to be extracted
            hx_get=f"/batch/progress/{job_id}",
            hx_trigger="every 1s",
            hx_target="#batch-view",
            hx_swap="innerHTML",
        )

    # Items exist - render with progressive loading
    return ReviewTable(
        job_id=job_id,
        items=items,
        is_progressive=job.status == JobStatus.PROCESSING,
        total_items=total_items,
        processed_items=job.processed_items,
    )


def render_batch_page():
    return Div(
        WorkflowHeader("upload"),
        Div(Div(UploadZone(), id="upload-section"), FileQueueList(), id="batch-view"),
        cls="batch-container animate-in",
    )
