import json

from fasthtml.common import *

from app.i18n import t
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
)
from customs_assistant.core.config import get_config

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
    batch_files.create(id=int, filename=str, content=bytes, is_primary=bool, session_id=str, pk="id")
else:
    cols = [c.name for c in batch_files.columns]
    if "session_id" not in cols:
        db.execute("ALTER TABLE batch_files ADD COLUMN session_id TEXT")
        db.execute("UPDATE batch_files SET session_id = 'legacy' WHERE session_id IS NULL")


def get_taric_url(taric_code: str | None, lang: str = "en") -> str | None:
    """Build a link to the EU TARIC measures page for a given code."""
    if not taric_code:
        return None
    clean = "".join(filter(str.isdigit, taric_code))
    if not clean:
        return None
    return (
        "https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp"
        f"?Taric={clean}&Lang={lang}&GoodsText=&Domain=TARIC&MeasType=&StartPub=&EndPub=&MeasExpr=&DatePicker="
    )


def get_session_batch_files(session_id: str):
    """Return all batch files for a given session, ordered by id."""
    return batch_files.rows_where("session_id = ?", [session_id], order_by="id")


def WorkflowHeader(active_step="upload"):
    steps = [
        ("upload", t("batch.upload_docs")),
        ("verify", t("batch.ocr_verify")),
        ("review", t("batch.result_review")),
    ]
    active_idx = next(i for i, (k, _) in enumerate(steps) if k == active_step)
    step_elements = []
    for i, (key, label) in enumerate(steps):
        if i == active_idx:
            dot_cls = "vibe-step-dot-active"
            text_cls = "vibe-step-text-active"
        elif i < active_idx:
            dot_cls = "vibe-step-dot-completed"
            text_cls = "vibe-step-text-completed"
        else:
            dot_cls = "vibe-step-dot-pending"
            text_cls = "vibe-step-text-pending"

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


def ConfidenceSummary(items, job_id):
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
    return Div(
        Span(
            I(cls="bi bi-check-circle me-1"),
            f"HIGH {high}",
            cls="summary-badge summary-badge-clickable summary-high",
            onclick=f"filterTableByConfidence('{job_id}', 'high')",
        ),
        Span(
            I(cls="bi bi-exclamation-triangle me-1"),
            f"MEDIUM {medium}",
            cls="summary-badge summary-badge-clickable summary-medium",
            onclick=f"filterTableByConfidence('{job_id}', 'medium')",
        ),
        Span(
            I(cls="bi bi-x-circle me-1"),
            f"LOW {low}",
            cls="summary-badge summary-badge-clickable summary-low",
            onclick=f"filterTableByConfidence('{job_id}', 'low')",
        ),
        cls="d-flex gap-2 flex-wrap",
    )


def FlushAccordion(title: str, content_id: str, content, initially_open: bool = False):
    """Flush-style accordion (no outer border) per DESIGN.md Section 5.

    Ticket 2: White background, flush dividers, 14px Semi-Bold #0F172A titles,
    #64748B chevron, no double borders.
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
            Span(title, style="font-size:14px; font-weight:600; color:#0F172A;"),
            I(cls=f"bi {chevron}", style="font-size:0.75rem; color:#64748B;"),
            type="button",
            onclick=toggle_js,
            cls="vibe-accordion-header",
            style=(
                "width:100%; display:flex; justify-content:space-between; align-items:center;"
                "padding:0.75rem 0; background:transparent;"
                "border:none; cursor:pointer;"
                "outline:none; box-shadow:none;"
            ),
        ),
        Div(content, id=content_id, cls="vibe-accordion-content", style=body_style + " background:#FFFFFF; max-width:100%; overflow-wrap:break-word;"),
        cls="vibe-accordion-item",
        style="background:#FFFFFF; border:none; border-radius:0; border-bottom:1px solid #E2E8F0;",
    )


def _build_origin_assessment_accordion(item_data: dict) -> object:
    """Build origin assessment accordion: dispatching country, proof of origin, agreement status."""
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

    if agreement_conditions_met is True or preference_eligible is True:
        conditions_indicator = Div(
            I(cls="bi bi-check-circle-fill", style="color:#166534; font-size:0.875rem; margin-right:0.5rem;"),
            Span(t("table.yes"), style="font-size:0.875rem; color:#166534; font-weight:500;"),
            cls="d-flex align-items-center",
        )
    elif agreement_conditions_met is False or preference_eligible is False:
        conditions_indicator = Div(
            I(cls="bi bi-x-circle-fill", style="color:#991B1B; font-size:0.875rem; margin-right:0.5rem;"),
            Span(t("table.no"), style="font-size:0.875rem; color:#991B1B; font-weight:500;"),
            cls="d-flex align-items-center",
        )
    else:
        conditions_indicator = Div(
            I(cls="bi bi-question-circle-fill", style="color:#64748B; font-size:0.875rem; margin-right:0.5rem;"),
            Span(t("table.status_pending"), style="font-size:0.875rem; color:#64748B; font-weight:500;"),
            cls="d-flex align-items-center",
        )

    label_style = "font-size:0.75rem; font-weight:500; color:#64748B; text-transform:uppercase; letter-spacing:0.025em; margin-bottom:0.25rem;"
    value_style = "font-size:0.875rem; color:#334155; font-weight:400;"

    accordion_content = Div(
        Div(
            Div("Dispatching Country", style=label_style),
            Div(dispatching_country, style=value_style),
            style="margin-bottom:1rem;",
        ),
        Div(
            Div("Proof of Origin Presented", style=label_style),
            Div(proof_of_origin, style=value_style),
            style="margin-bottom:1rem;",
        ),
        Div(
            Div("Agreement Conditions Met", style=label_style),
            conditions_indicator,
            style="margin-bottom:0;",
        ),
        style="padding:1rem 0;",
    )

    return FlushAccordion(
        t("panel.origin_assessment"),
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

    conf = d.get("classification_confidence", "medium") or "medium"
    if hasattr(conf, "name"):
        conf = conf.name.lower()
    elif hasattr(conf, "value"):
        conf = conf.value.lower()

    taric_code = d.get("taric_code", "N/A")
    taric_desc = d.get("description", "")

    if taric_code and len(taric_code) >= 10:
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

    needs_clarification = conf in ("low", "medium")
    clarification_text = d.get(
        "clarification", d.get("clarification_needed", "Item requires review.")
    )

    invoice_value = d.get("invoice_value", 0)
    duty_rate = d.get("duty_rate")
    duty_amount = d.get("duty_amount")
    origin_country = d.get("origin_country", "N/A")
    regulatory_warnings = [str(value) for value in d.get("regulatory_warnings", []) if value]
    regulatory_citations = [str(value) for value in d.get("regulatory_citations", []) if value]
    taric_measures_url = get_taric_url(taric_code)
    missing_information = [str(value) for value in d.get("missing_information", []) if value]
    missing_information_text = " ".join(missing_information + regulatory_warnings).lower()
    manual_signoff_required = bool(d.get("manual_signoff_required"))
    show_manufacturer_capture = "manufacturer" in missing_information_text
    show_additional_code_capture = "additional taric" in missing_information_text or "additional code" in missing_information_text
    show_quota_capture = "quota" in missing_information_text
    show_proof_capture = "proof" in missing_information_text or "licence" in missing_information_text or "license" in missing_information_text
    show_manual_signoff_capture = manual_signoff_required or "manual signoff" in missing_information_text

    # Format duty values — None means duty lookup was blocked
    duty_rate_display = f"{duty_rate:.2f}%" if duty_rate is not None else "⚠️ Pending — Duty Rate Unavailable"
    duty_amount_display = f"€ {duty_amount:,.2f}" if duty_amount is not None else "⚠️ Pending — Duty Rate Unavailable"

    is_reviewed = d.get("status") == "reviewed" or d.get("reviewed_at") is not None
    is_resolved = d.get("resolution_status") == "resolved"
    is_approved = d.get("approved", False)

    def make_flush_accordion(title, content, acc_id):
        toggle_js = (
            f"var b=document.getElementById('{acc_id}');"
            f"var i=this.querySelector('i');"
            f"if(b.style.display==='none'){{b.style.display='';i.classList.replace('bi-chevron-down','bi-chevron-up');}}"
            f"else{{b.style.display='none';i.classList.replace('bi-chevron-up','bi-chevron-down');}}"
        )
        return Div(
            Button(
                Span(title, style="font-size:14px; font-weight:600; color:#0F172A;"),
                I(cls="bi bi-chevron-down", style="font-size:0.75rem; color:#64748B; flex-shrink:0;"),
                type="button",
                onclick=toggle_js,
                cls="vibe-accordion-header",
                style=(
                    "width:100%; display:flex; justify-content:space-between; align-items:center;"
                    "padding:0.75rem 1rem; background:transparent;"
                    "border:none; cursor:pointer;"
                    "outline:none; box-shadow:none;"
                )
            ),
            Div(content, id=acc_id, cls="vibe-accordion-content", style="display:none; background:#FFFFFF; max-width:100%; overflow-wrap:break-word;"),
            cls="vibe-accordion-item",
            style="background:#FFFFFF; border:none; border-radius:0; border-bottom:1px solid #E2E8F0;"
        )

    def _hierarchy_item(label, code, description, is_last=False):
        """Render a single hierarchy level with Chat UI styling (vertical tree layout)."""
        line_color = "#E2E8F0"
        label_style = "font-size:0.875rem; font-weight:600; color:#1d4ed8;" if is_last else "font-size:0.875rem; font-weight:600; color:#1E293B;"
        box_style = "padding:0.125rem 0.375rem;"
        if is_last:
            box_style += " background:#eff6ff; border-radius:4px;"

        desc_el = (
            Span(f" — {description}", style="color:#64748B; font-weight:600; font-size:0.875rem;")
            if description and is_last else
            Span(f" — {description}", style="color:#64748B; font-weight:400; font-size:0.875rem;")
            if description else None
        )

        return Div(
            Div(style=f"width: 1.5rem; height: 1px; margin-top: 0.6rem; flex-shrink: 0; background-color: {line_color};"),
            Div(
                Span(label, style=label_style),
                desc_el,
                style=box_style + " max-width:100%; overflow-wrap:break-word;"
            ),
            style="display: flex; align-items: flex-start; gap: 1rem;"
        )

    hierarchy_content = None
    if hierarchy_items:
        # Build hierarchy with descriptions from JSON
        hier_descs = {}
        try:
            from app.pages.chat.fasthtml_routes import _get_hierarchy_descriptions
            clean_taric = "".join(filter(str.isdigit, taric_code))
            hier_descs = _get_hierarchy_descriptions(clean_taric)
        except Exception:
            pass

        hierarchy_levels = []
        if len(taric_code) >= 2:
            hierarchy_levels.append(_hierarchy_item(f"Chapter {taric_code[:2]}", taric_code[:2], hier_descs.get('chapter'), is_last=False))
        if len(taric_code) >= 4:
            hierarchy_levels.append(_hierarchy_item(f"Heading {taric_code[:2]}.{taric_code[2:4]}", taric_code[:4], hier_descs.get('heading'), is_last=False))
        if len(taric_code) >= 6:
            hierarchy_levels.append(_hierarchy_item(f"Subheading {taric_code[:4]}.{taric_code[4:6]}", taric_code[:6], hier_descs.get('subheading'), is_last=False))
        if len(taric_code) >= 8:
            hierarchy_levels.append(_hierarchy_item(f"CN Code {taric_code[:4]}.{taric_code[4:6]}.{taric_code[6:8]}", taric_code[:8], taric_desc, is_last=len(taric_code) < 10))
        if len(taric_code) >= 10:
            hierarchy_levels.append(_hierarchy_item(f"TARIC {taric_code}", taric_code, taric_desc, is_last=True))

        hierarchy_content = Div(
            *hierarchy_levels,
            style="padding: 1rem 1rem 1.25rem 1.25rem; border-left: 2px solid #E2E8F0; margin-left: 1rem; display: flex; flex-direction: column; gap: 0.75rem;"
        )

    regulatory_review_form = None
    if regulatory_warnings and (
        show_manufacturer_capture
        or show_additional_code_capture
        or show_quota_capture
        or show_proof_capture
        or show_manual_signoff_capture
    ):
        regulatory_review_form = Form(
            Div(
                I(cls="bi bi-clipboard-check", style="color:#854D0E; font-size:0.875rem;"),
                Span("Reviewer capture", style="font-size:13px; font-weight:600; color:#854D0E;"),
                style="display:flex; align-items:center; gap:0.5rem; margin-bottom:0.75rem;",
            ),
            Div(
                Label("Manufacturer", style="font-size:12px; font-weight:600; color:#64748B; margin-bottom:0.25rem;")
                if show_manufacturer_capture else None,
                Input(
                    type="text",
                    name="manufacturer_name",
                    value=d.get("manufacturer_name") or "",
                    placeholder="Manufacturer name",
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ) if show_manufacturer_capture else None,
                cls="mb-2",
            ) if show_manufacturer_capture else None,
            Div(
                Label("Additional TARIC code", style="font-size:12px; font-weight:600; color:#64748B; margin-bottom:0.25rem;")
                if show_additional_code_capture else None,
                Input(
                    type="text",
                    name="additional_taric_code",
                    value=d.get("additional_taric_code") or "",
                    placeholder="Additional code",
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ) if show_additional_code_capture else None,
                cls="mb-2",
            ) if show_additional_code_capture else None,
            Div(
                Label(
                    Input(
                        type="checkbox",
                        name="quota_claim",
                        value="true",
                        checked=d.get("quota_claim") is True,
                        cls="form-check-input me-2",
                    ),
                    "Quota claim intended",
                    cls="form-check-label",
                    style="font-size:13px; color:#334155;",
                ),
                cls="form-check mb-2",
            ) if show_quota_capture else None,
            Div(
                Label(
                    Input(
                        type="checkbox",
                        name="proof_or_licence_present",
                        value="true",
                        checked=d.get("proof_or_licence_present") is True,
                        cls="form-check-input me-2",
                    ),
                    "Proof/licence present",
                    cls="form-check-label",
                    style="font-size:13px; color:#334155;",
                ),
                cls="form-check mb-2",
            ) if show_proof_capture else None,
            Div(
                Label(
                    Input(
                        type="checkbox",
                        name="manual_signoff_completed",
                        value="true",
                        checked=d.get("manual_signoff_completed") is True,
                        cls="form-check-input me-2",
                    ),
                    "Manual signoff completed",
                    cls="form-check-label",
                    style="font-size:13px; color:#334155;",
                ),
                cls="form-check mb-2",
            ) if show_manual_signoff_capture else None,
            Textarea(
                d.get("manual_signoff_comment") or "",
                name="manual_signoff_comment",
                placeholder="Review note or licence reference",
                rows="2",
                cls="form-control form-control-sm mb-2",
                style="font-size:13px;",
            ) if show_manual_signoff_capture else None,
            Button(
                I(cls="bi bi-save me-1"),
                "Save review fields",
                type="submit",
                cls="vibe-batch-action-btn vibe-batch-action-secondary w-100",
                style="font-size:13px; padding:0.5rem 0.75rem;",
            ),
            hx_post=f"/batch/item/{job_id}/{idx}/regulatory-review",
            hx_target="#detail-panel-container",
            style="background:#FFFBEB; border:1px solid #FDE68A; border-radius:8px; padding:0.75rem; margin-top:0.75rem;",
        )

    valuation_content = Div(
        Div(
            Div("Invoice Value", style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(f"€ {invoice_value}", style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace; text-align:right;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
        ),
        Div(
            Div("Duty Rate", style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(duty_rate_display, style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace; text-align:right;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
        ),
        Div(
            Div("Duty Amount", style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(duty_amount_display, style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace; text-align:right;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0;"
        ),
        Div(
            Div("Regulatory Measures", style="font-size:12px; font-weight:500; color:#64748B; text-transform:uppercase; margin-bottom:0.5rem;"),
            Ul(
                *[
                    Li(
                        warning,
                        style="font-size:13px; color:#854D0E; margin-bottom:0.25rem;",
                    )
                    for warning in regulatory_warnings
                ],
                style="padding-left:1rem; margin-bottom:0.5rem;",
            ) if regulatory_warnings else P("No surfaced regulatory measures.", style="font-size:13px; color:#64748B; margin-bottom:0.5rem;"),
            Div(
                *[
                    Div(citation, style="font-size:12px; color:#64748B; margin-bottom:0.25rem;")
                    for citation in regulatory_citations
                ],
                style="margin-bottom:0.5rem;",
            ) if regulatory_citations else None,
            A(
                "Open TARIC measures",
                href=taric_measures_url,
                target="_blank",
                rel="noopener",
                style="font-size:12px; color:#2563EB; font-weight:500;",
            ) if taric_measures_url and regulatory_warnings else None,
            regulatory_review_form,
            style="padding:0.75rem 0 0; border-top:1px solid #F1F5F9; margin-top:0.75rem;",
        ),
        style="padding:0.25rem 0;"
    )

    # Origin accordion content
    origin_preference = d.get("origin_preference", "")
    origin_status = d.get("origin_status", "")
    origin_confidence = d.get("origin_confidence", "medium")

    # Determine origin status display
    if origin_status == "likely_qualifies":
        qual_text, qual_cls = t("status.likely_qualifies"), "vibe-origin-qualifies"
    elif origin_status == "likely_does_not_qualify":
        qual_text, qual_cls = t("status.likely_not_qualifies"), "vibe-origin-not-qualifies"
    elif origin_status == "requires_more_info":
        qual_text, qual_cls = t("status.requires_info"), "vibe-origin-unknown"
    else:
        qual_text, qual_cls = t("status.pending"), "vibe-origin-unknown"

    origin_content = Div(
        Div(
            Div(
                Div(qual_text, cls=f"vibe-origin-badge {qual_cls}"),
                cls="mb-3"
            ) if origin_status else Div(
                Div("No origin analysis available", style="font-size:14px; color:#64748B;"),
                cls="mb-3"
            ),
            Div(
                Div("Origin Country", style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_country, style="font-size:14px; font-weight:400; color:#334155;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
            ) if origin_country and origin_country != "N/A" else None,
            Div(
                Div("Preference Status", style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_preference or "Not determined", style="font-size:14px; font-weight:400; color:#334155;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
            ) if origin_preference else None,
            Div(
                Div("Confidence", style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_confidence.upper(), style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0;"
            ) if origin_status else None,
            style="padding:0.25rem 0;"
        )
    )

    return Div(
        Div(
            Div(
                H5(t("panel.item_details"), cls="vibe-batch-detail-title"),
                Button(
                    I(cls="bi bi-x"),
                    cls="vibe-batch-detail-close",
                    hx_get="/batch/item/clear-detail",
                    hx_target="#detail-panel-container",
                ),
                cls="vibe-batch-detail-header",
            ),
            Div(
                Div(
                    Div(
                        taric_code,
                        style=(
                            "font-family:'JetBrains Mono', 'SF Mono', ui-monospace, monospace;"
                            "font-size:16px; font-weight:500; color:#0F172A;"
                        )
                    ),
                    Div(taric_desc, style="font-size:0.8125rem; color:#64748B; margin-top:0.5rem;"),
                    cls="mb-4"
                )
                if taric_code != "N/A"
                else None,
                Div(
                    Div(
                        Span(
                            I(cls="bi bi-shield-check me-1"),
                            f"{conf.upper()} Confidence",
                            cls=f"vibe-conf-pill vibe-conf-{conf}",
                        ),
                        cls="mb-3"
                    )
                    if not is_reviewed
                    else None
                ),
                Div(
                    Div(
                        P(clarification_text),
                        Div(
                            Button(
                                I(cls="bi bi-check-circle me-1"),
                                t("panel.accept_as_is"),
                                cls="vibe-batch-action-btn vibe-batch-action-secondary",
                                hx_post=f"/batch/item/{job_id}/{idx}/accept",
                                hx_target="#detail-panel-container",
                            ),
                            Button(
                                I(cls="bi bi-plus-circle me-1"),
                                t("panel.add_details"),
                                cls="vibe-batch-action-btn vibe-batch-action-warning-primary",
                                hx_post=f"/batch/item/{job_id}/{idx}/add-details",
                                hx_target="#detail-panel-container",
                            ),
                            cls="d-flex gap-0.5rem"
                        ),
                        cls="vibe-batch-clarification-alert"
                    )
                    if needs_clarification
                    and not is_reviewed
                    and not is_resolved
                    and not show_add_details
                    else None
                ),
                Div(
                    Div(
                        P(
                            t("panel.add_details"),
                        ),
                        Textarea(
                            name="additional_details",
                            placeholder=t("panel.add_details_placeholder"),
                            cls="vibe-batch-details-textarea",
                            rows="4",
                        ),
                        Div(
                            Button(
                                t("btn.cancel"),
                                cls="vibe-batch-action-btn vibe-batch-action-ghost",
                                hx_post=f"/batch/item/{job_id}/{idx}/detail",
                                hx_target="#detail-panel-container",
                            ),
                            Button(
                                I(cls="bi bi-check-circle me-1"),
                                t("btn.submit"),
                                cls="vibe-batch-action-btn vibe-batch-action-warning-primary",
                                hx_post=f"/batch/item/{job_id}/{idx}/submit-details",
                                hx_target="#detail-panel-container",
                            ),
                            cls="d-flex gap-0.5rem mt-3"
                        ),
                        cls="vibe-batch-add-details-alert"
                    ),
                    cls="mb-4"
                )
                if needs_clarification
                and not is_reviewed
                and not is_resolved
                and show_add_details
                else None,
                Div(
                    Div(
                        Div(
                            I(cls="bi bi-check-circle-fill me-2"),
                            Span(t("table.status_success"), cls="fw-semibold"),
                            style="color:#166534; font-weight:600;"
                        ),
                        P(
                            t("panel.item_accepted"),
                            style="font-size:0.8125rem; color:#64748B; margin:0;"
                        ),
                        cls="text-center py-3"
                    ),
                    style="background:#DCFCE7; border:1px solid #bbf7d0; border-radius:8px; padding:1rem; margin-bottom:1rem;"
                )
                if is_resolved
                else None,
                make_flush_accordion(t("panel.classification_hierarchy"), hierarchy_content, f"hierarchy-{job_id}-{idx}")
                if hierarchy_content
                else None,
                make_flush_accordion(t("panel.valuation_duty"), valuation_content, f"valuation-{job_id}-{idx}"),
                make_flush_accordion(t("panel.origin"), origin_content, f"origin-{job_id}-{idx}"),
                _build_origin_assessment_accordion(d),
                Div(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1"),
                        t("table.status_success"),
                        cls="vibe-batch-reviewed-badge",
                    ),
                    cls="mb-3"
                )
                if is_reviewed
                else None,
                Div(
                    Button(
                        I(cls="bi bi-check-circle me-1"),
                        t("panel.mark_reviewed"),
                        cls="vibe-batch-action-btn vibe-batch-action-primary w-100",
                        hx_post=f"/batch/item/{job_id}/{idx}/review",
                        hx_target="#detail-panel-container",
                    )
                    if not is_reviewed
                    else None,
                    Button(
                        I(cls="bi bi-check-all me-1"),
                        t("table.approved") if is_approved else t("table.approve"),
                        cls=f"vibe-batch-action-btn {'vibe-batch-action-approved' if is_approved else 'vibe-batch-action-approve'} w-100 mt-2",
                        hx_post=f"/batch/item/{job_id}/{idx}/approve",
                        hx_target="#detail-panel-container",
                        disabled=is_approved,
                    ),
                    style="margin-top: 24px;"
                ),
                cls="vibe-batch-detail-body",
            ),
            cls="vibe-batch-detail-panel",
        ),
        id="detail-panel-container",
        cls="vibe-batch-detail-col",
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
    """Generate confidence badge or skeleton."""
    if is_skeleton:
        return Span(cls="skeleton-badge")
    cls = (
        f"conf-badge conf-badge-{conf}"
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

            is_approved = d.get("approved", False)

            # Determine row classes based on active/approved state
            row_cls = "review-table-row"
            if active_idx == idx:
                row_cls += " review-table-row-active"
            if is_approved:
                row_cls += " review-table-row-approved"

            # Check if item is resolved (accepted as-is or details submitted)
            is_resolved = d.get("resolution_status") == "resolved"

            # Clarification column - muted when resolved
            clarification_val = d.get("clarification") or d.get("clarification_needed")
            if is_resolved:
                clarification_cell = Td(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1 text-emerald-600"),
                        Span(t("table.status_success"), cls="text-emerald-700 fw-medium"),
                        cls="d-flex align-items-center gap-1",
                    ),
                    cls="text-truncate",
                    style="max-width: 300px;",
                )
            elif clarification_val:
                clarification_cell = Td(
                    Div(
                        I(cls="bi bi-exclamation-triangle-fill me-1"),
                        Span(t("table.clarification_needed"), cls="fw-medium"),
                        cls="vibe-batch-action-status-badge vibe-batch-action-status-clarification d-flex align-items-center gap-1",
                    ),
                    cls="text-truncate",
                    style="max-width: 300px;",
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
                            cls="row-approve-checkbox",
                            data_idx=str(idx),
                            checked=is_approved,
                            onclick="event.stopPropagation(); updateApproveButton()",
                        ),
                        style="width:40px; text-align:center; vertical-align:middle;",
                    ),
                    Td(
                        d.get("description", ""),
                        cls="text-truncate",
                        style="max-width: 250px; font-weight: 500;",
                    ),
                    Td(
                        d.get("taric_code", ""),
                        style='font-family: "JetBrains Mono", "SF Mono", monospace; color: #4b5563;',
                    ),
                    clarification_cell,
                    Td(ConfidencePill(conf)),
                    Td(d.get("origin_country") or "—"),
                    Td(
                        f"{d.get('invoice_value'):.2f}" if isinstance(d.get("invoice_value"), (int, float)) else (str(d.get("invoice_value") or "—")),
                        cls="text-end",
                    ),
                    Td(
                        "⚠️ Pending" if d.get("duty_amount") is None else str(d.get("duty_amount") or "—"),
                        cls="text-end",
                        style="font-weight: 600; color: #b45309;" if d.get("duty_amount") is None else "font-weight: 600;",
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
        # H3 heading moves into summary-bar row; collapse this section to a no-op anchor.
        return Div(
            id="review-table-header",
            hx_swap_oob="outerHTML:#review-table-header" if oob else None,
        )

    heading = f"{total} docs to process"
    bar_style = f"width: {progress_pct}%; height: 8px;"
    progress_bar = Div(
        Div(cls="progress-bar-fill animated", style=bar_style),
        cls="progress-bar-container w-100 mb-0",
    )

    return Div(
        Div(
            H3(heading, cls="h5 font-semibold"),
            cls="d-flex justify-content-between align-items-center",
        ),
        progress_bar,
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

    # HTMX 2.0: oobSwap() removes the hx-swap-oob attribute but does NOT remove
    # the element from the primary fragment. wrapping OOB elements in <template>
    # makes HTMX process their OOB swaps and then discard the template entirely
    # before the main swap — preventing header/tbody from being injected at the
    # poller's DOM position on every poll cycle.
    return poller, Template(header, tbody)


def _build_review_grid_script(job_id: str, items: list, is_progressive: bool = False) -> str:
    """Return the JS that initialises the review AG Grid.

    Shared by ReviewTable and ProgressiveReviewTable so column definitions,
    event handlers, and filter helpers stay in one place.
    """
    row_data_json = json.dumps([
        {
            'select': False,
            'description': d.get('description', ''),
            'taric_code': d.get('taric_code', ''),
            'clarification': 'Resolved' if d.get('resolution_status') == 'resolved' else (d.get('clarification') or d.get('clarification_needed') or ''),
            'classification_confidence': (d.get('classification_confidence', 'medium').name if hasattr(d.get('classification_confidence'), 'name') else (d.get('classification_confidence') or 'medium')).lower(),
            'origin_country': d.get('origin_country') or '—',
            'invoice_value': d.get('invoice_value'),
            'duty_amount': d.get('duty_amount'),
            'approved': d.get('approved', False),
            'idx': idx,
        }
        for idx, item in enumerate(items)
        for d in [item if isinstance(item, dict) else (item.model_dump() if hasattr(item, 'model_dump') else item.dict())]
    ])
    get_row_id = "getRowId: function(params) { return params.data.idx.toString(); }," if is_progressive else ""
    return f"""
(function() {{
    const columnDefs = [
        {{
            headerName: '',
            field: 'select',
            width: 40,
            checkboxSelection: true,
            headerCheckboxSelection: true,
            resizable: false,
            sortable: false,
            filter: false,
            suppressMenu: true,
            pinned: 'left'
        }},
        {{
            headerName: 'DESCRIPTION',
            field: 'description',
            flex: 3,
            minWidth: 250,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            editable: true,
            tooltipField: 'description',
            cellClass: 'cell-description'
        }},
        {{
            headerName: 'TARIC',
            field: 'taric_code',
            width: 120,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellClass: 'cell-monospace'
        }},
        {{
            headerName: 'ACTION REQUIRED',
            field: 'clarification',
            width: 160,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellRenderer: function(params) {{
                if (params.value === 'Resolved') {{
                    return '<span class="text-emerald-700 fw-medium"><i class="bi bi-check-circle-fill me-1"></i>Resolved</span>';
                }}
                if (params.value) {{
                    return '<span class="vibe-batch-action-status-badge vibe-batch-action-status-clarification"><i class="bi bi-exclamation-triangle-fill me-1"></i>Clarification Needed</span>';
                }}
                return '—';
            }}
        }},
        {{
            headerName: 'CONFIDENCE',
            field: 'classification_confidence',
            width: 120,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellRenderer: function(params) {{
                const conf = (params.value || 'medium').toLowerCase();
                return '<span class="conf-badge conf-badge-' + conf + '">' + conf.toUpperCase() + '</span>';
            }}
        }},
        {{
            headerName: 'ORIGIN',
            field: 'origin_country',
            width: 100,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            editable: true
        }},
        {{
            headerName: 'VALUE',
            field: 'invoice_value',
            width: 100,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            editable: true,
            type: 'numericColumn',
            cellClass: 'cell-numeric',
            valueFormatter: function(params) {{
                if (params.value === null || params.value === undefined) return '—';
                return params.value.toFixed(2);
            }}
        }},
        {{
            headerName: 'DUTY €',
            field: 'duty_amount',
            width: 100,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            type: 'numericColumn',
            cellClass: 'cell-numeric font-weight-semibold',
            valueFormatter: function(params) {{
                if (params.value === null || params.value === undefined) return '—';
                return params.value.toFixed(2);
            }}
        }}
    ];

    const rowData = {row_data_json};

    const gridOptions = {{
        columnDefs: columnDefs,
        rowData: rowData,
        rowHeight: 48,
        headerHeight: 40,
        defaultColDef: {{
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true
        }},
        enableBrowserTooltips: true,
        tooltipShowDelay: 0,
        tooltipHideDelay: 2000,
        rowSelection: 'multiple',
        {get_row_id}
        onRowClicked: function(event) {{
            if (window.lastSelectedRowIdx === event.data.idx) {{
                // Clicked already-selected row — deselect and close panel
                event.api.deselectAll();
                window.lastSelectedRowIdx = null;
                htmx.ajax('GET', '/batch/item/clear-detail', '#detail-panel-container');
            }} else {{
                window.lastSelectedRowIdx = event.data.idx;
                htmx.ajax('GET', '/batch/item/{job_id}/' + event.data.idx + '/detail', '#detail-panel-container');
            }}
        }},
        onSelectionChanged: function(event) {{
            const selectedRows = window.reviewGridApi ? window.reviewGridApi.getSelectedRows() : [];
            const btn = document.getElementById('approve-selected-btn');
            if (btn) btn.disabled = selectedRows.length === 0;
            document.querySelectorAll('input[name="approve_idx"]').forEach(function(el) {{ el.remove(); }});
            selectedRows.forEach(function(row) {{
                const hidden = document.createElement('input');
                hidden.type = 'hidden';
                hidden.name = 'approve_idx';
                hidden.value = row.idx;
                if (btn && btn.parentNode) btn.parentNode.appendChild(hidden);
            }});
            if (selectedRows.length === 0) {{
                window.lastSelectedRowIdx = null;
            }}
        }},
        onGridReady: function(params) {{
            window.lastSelectedRowIdx = null;
            params.api.sizeColumnsToFit();
        }}
    }};

    const gridDiv = document.getElementById('review-ag-grid');
    if (gridDiv && typeof agGrid !== 'undefined') {{
        new agGrid.Grid(gridDiv, gridOptions);
        window.reviewGridApi = gridOptions.api;
    }}

    window.filterTableByConfidence = function(jobId, confidence) {{
        if (!window.reviewGridApi) return;
        const filterInstance = window.reviewGridApi.getFilterInstance('classification_confidence');
        if (confidence === 'all') {{
            filterInstance.setModel(null);
        }} else {{
            filterInstance.setModel({{ type: 'equals', filter: confidence }});
        }}
        window.reviewGridApi.onFilterChanged();
    }};
}})();
"""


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
                    # Processing card (centered) or summary bar (complete)
                    Div(
                        Div(
                            Div(cls="vibe-processing-spinner"),
                            P("Processing Documents...", cls="vibe-processing-title"),
                            P(f"Extracted {processed} of {total} items.", cls="vibe-processing-subtitle"),
                            Div(
                                Div(cls="vibe-processing-progress-fill", style=f"width: {progress_pct}%"),
                                cls="vibe-processing-progress-track",
                            ),
                            cls="vibe-processing-card-content",
                        ),
                        cls="vibe-processing-card",
                    ) if not is_complete else Div(
                        Div(
                            H3(f"{total} items require review", cls="h5 font-semibold mb-0 me-3"),
                            Span("Summary:", cls="small fw-bold text-slate-700 me-2"),
                            ConfidenceSummary(items, job_id),
                            cls="summary-bar-left",
                        ),
                        Div(
                            Button(
                                I(cls="bi bi-check-all me-1"),
                                t("batch.approve_selected"),
                                id="approve-selected-btn",
                                cls="vibe-approve-selected-btn",
                                disabled=True,
                                hx_post=f"/batch/item/{job_id}/approve-selected",
                                hx_target="#review-table-body",
                                hx_swap="outerHTML",
                                hx_include="[name='approve_idx']",
                            ),
                            A(
                                I(cls="bi bi-download me-1"),
                                t("results.csv"),
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/csv",
                                download=True,
                            ),
                            A(
                                I(cls="bi bi-download me-1"),
                                t("batch.excel"),
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/excel",
                                download=True,
                            ),
                            *(
                                [
                                    A(
                                        I(cls="bi bi-download me-1"),
                                        t("results.xml"),
                                        cls="vibe-batch-export-btn",
                                        href=f"/batch/export/{job_id}/xml",
                                        download=True,
                                    ),
                                ]
                                if getattr(get_config(), "feature_xml_export", False)
                                else [
                                    Span(
                                        I(cls="bi bi-file-earmark-code me-1"),
                                        t("results.xml"),
                                        cls="vibe-batch-export-btn disabled",
                                        title="XML export — Q3 roadmap",
                                        style="opacity:0.5;cursor:not-allowed;text-decoration:none;",
                                    ),
                                ]
                            ),
                            cls="summary-bar-right",
                        ),
                        cls="summary-bar",
                    ),
                    # AG Grid Table
                    Div(
                        Div(id="review-ag-grid", cls="ag-theme-alpine", style="height: 100%; width: 100%;"),
                        Script(_build_review_grid_script(job_id, items, is_progressive=False)),
                        cls="flex-1 overflow-auto ag-grid-container",
                    ),
                    cls="vibe-batch-table-col",
                ),
                # Detail panel container (inline side panel)
                Div(id="detail-panel-container", style="display:none;"),
                cls="vibe-batch-review-layout",
            ),
            Script("""
                document.body.addEventListener('htmx:afterSwap', function(e) {
                    if (e.detail.target && e.detail.target.id === 'detail-panel-container') {
                        setTimeout(function() {
                            if (window.reviewGridApi) window.reviewGridApi.sizeColumnsToFit();
                        }, 50);
                    }
                });
            """),
            cls="review-table-card animate-in workflow-content",
            id="review-table-container",
        ),
        poller,
        Script("""
            // Confidence filter — confidence pill is now col index 4 (after checkbox col)
            window.filterTableByConfidence = function(jobId, confidence) {
                const tbody = document.getElementById('review-table-body');
                if (!tbody) return;
                const rows = tbody.querySelectorAll('tr');
                rows.forEach(function(row) {
                    const confCell = row.children[4];
                    if (!confCell) return;
                    const confText = confCell.textContent.trim().toLowerCase();
                    var shouldShow = false;
                    if (confidence === 'all') {
                        shouldShow = true;
                    } else if (confidence === 'high' && confText.includes('high')) {
                        shouldShow = true;
                    } else if (confidence === 'medium' && confText.includes('medium')) {
                        shouldShow = true;
                    } else if (confidence === 'low' && confText.includes('low')) {
                        shouldShow = true;
                    }
                    row.style.display = shouldShow ? '' : 'none';
                });
                // Update active state on badges
                document.querySelectorAll('.summary-badge').forEach(function(badge) {
                    badge.classList.remove('summary-badge-active');
                });
                event.target.closest('.summary-badge').classList.add('summary-badge-active');
            };

            // Enable/disable "Approve Selected" button based on checked checkboxes
            window.updateApproveButton = function() {
                var checked = document.querySelectorAll('.row-approve-checkbox:checked');
                var btn = document.getElementById('approve-selected-btn');
                if (!btn) return;
                btn.disabled = checked.length === 0;
                // Rebuild hidden inputs so HTMX carries the selected indices
                document.querySelectorAll('input[name="approve_idx"]').forEach(function(el) {
                    el.remove();
                });
                checked.forEach(function(cb) {
                    var hidden = document.createElement('input');
                    hidden.type = 'hidden';
                    hidden.name = 'approve_idx';
                    hidden.value = cb.dataset.idx;
                    btn.parentNode.appendChild(hidden);
                });
            };
        """),
    )


def OcrTextPanel(ocr_text: str) -> object:
    """Right-panel OCR text content.

    Returned standalone by the tab-switch route so only this panel is swapped
    (no full-page blink).  Also used inline by OcrVerificationPanel on initial render.
    """
    return Div(
        Div(
            Div(
                I(cls="bi bi-file-text me-2"),
                "EXTRACTED TEXT",
                cls="fw-bold small text-slate-500",
            ),
            Div(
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
                    cls="segmented-control",
                ),
                Div(
                    I(cls="bi bi-pencil-square", style="color: #64748B; cursor: pointer;", onclick="document.getElementById('ocr-markdown-preview').focus()"),
                    cls="d-flex align-items-center ms-3",
                ),
                cls="d-flex align-items-center",
            ),
            cls="extracted-text-header",
        ),
        # Formatted Markdown View — rendered but contenteditable
        Div(
            # Content area with markdown preview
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
                cls="ocr-text-content",
            ),
            cls="ocr-text-container",
            id="structured-view",
            style="display: flex; flex-direction: column; flex: 1;",
        ),
        Script("""
(function() {
    var preview = document.getElementById('ocr-markdown-preview');
    var hidden  = document.getElementById('ocr-text-hidden');
    var container = document.getElementById('structured-view');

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

    function showFocusState() {
        if (container) container.classList.add('focused');
    }

    function hideFocusState() {
        if (container) container.classList.remove('focused');
    }

    if (preview) {
        preview.addEventListener('focus', showFocusState);
        preview.addEventListener('input', function() {
            if (hidden) hidden.value = preview.innerText;
        });
        preview.addEventListener('blur', hideFocusState);
    }

    document.addEventListener('input', function(e) {
        if (e.target && e.target.id === 'ocr-text-raw') {
            if (hidden) hidden.value = e.target.value;
            renderMd(e.target.value);
        }
    });
})();
"""),
        # Raw View (editable textarea — full markdown source)
        Div(
            # Content area with textarea
            Div(
                Textarea(
                    ocr_text or "Loading extracted text...",
                    id="ocr-text-raw",
                    name="ocr_text_raw",
                    cls="extracted-text-area",
                ),
                # Hidden textarea for form submission
                Textarea(
                    ocr_text,
                    name="ocr_text",
                    id="ocr-text-hidden-raw",
                    style="display:none;",
                    aria_hidden="true",
                ),
                cls="ocr-text-content",
            ),
            cls="ocr-text-container",
            id="raw-view",
            style="display: none; flex-direction: column; flex: 1;",
        ),
        Script("""
(function() {
    var rawTextarea = document.getElementById('ocr-text-raw');
    var container = document.getElementById('raw-view');
    var hidden = document.getElementById('ocr-text-hidden-raw');
    var preview = document.getElementById('ocr-markdown-preview');

    function showFocusState() {
        if (container) container.classList.add('focused');
    }

    function hideFocusState() {
        if (container) container.classList.remove('focused');
    }

    if (rawTextarea) {
        rawTextarea.addEventListener('focus', showFocusState);
        rawTextarea.addEventListener('input', function() {
            if (hidden) hidden.value = rawTextarea.value;
            if (preview && typeof marked !== 'undefined') {
                preview.innerHTML = marked.parse(rawTextarea.value);
            }
        });
        rawTextarea.addEventListener('blur', hideFocusState);
    }
})();
"""),
        cls="verification-right",
        id="verification-right",
    )


def OcrVerificationPanel(active_file_id: int, extracted_text: str = "", session_id: str = "") -> object:
    """Side-by-side verification panel with file tabs.

    PDF viewers for ALL files are pre-rendered (hidden) so tab switches are
    instant client-side show/hide — no full panel re-render, no blink.
    OCR text for non-active files is pre-warmed in the background so the
    right-panel HTMX swap is served from cache.
    """
    files = list(get_session_batch_files(session_id or "legacy"))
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
                            I(cls="bi bi-chevron-left", style="font-size: 0.75rem;"),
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
                            I(cls="bi bi-chevron-right", style="font-size: 0.75rem;"),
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
                            I(cls="bi bi-dash", style="font-size: 0.75rem;"),
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="zoom-out",
                        ),
                        Span("100%", id=f"pdf-zoom-level-{fid}", cls="pdf-zoom-level"),
                        Button(
                            I(cls="bi bi-plus", style="font-size: 0.75rem;"),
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
                    H3(t("ocr.verify_docs"), cls="h5 font-semibold mb-0"),
                    Span(
                        f"{files.index(active_file) + 1}/{len(files)}",
                        cls="badge bg-indigo-100 text-primary ms-2 fw-bold",
                        id="verify-doc-counter",
                    ),
                    cls="d-flex align-items-center",
                ),
                Button(
                    I(cls="bi bi-check-circle me-2"),
                    t("ocr.confirm_process"),
                    hx_post="/batch/process/confirmed",
                    hx_target="#batch-view",
                    hx_include="[name='ocr_text'], #batch-origin-controls input, #batch-origin-controls select",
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
                        t("ocr.side_by_side"),
                        cls="seg-btn active",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.removeProperty('display');r.style.removeProperty('display')})(this)",
                    ),
                    Button(
                        t("ocr.doc_only"),
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.removeProperty('display');r.style.setProperty('display','none','important')})(this)",
                    ),
                    Button(
                        t("ocr.text_only"),
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.setProperty('display','none','important');r.style.removeProperty('display')})(this)",
                    ),
                    cls="segmented-control",
                ),
                Div(
                    Span(
                        I(cls="bi bi-check-circle-fill me-1"),
                        t("ocr.complete"),
                        cls="badge bg-emerald-100 text-emerald-700",
                    ),
                    cls="ms-auto",
                ),
                cls="verification-toolbar",
            ),
            Div(
                BatchOriginControls(),
                cls="p-3 border-bottom bg-slate-50",
            ),
            # Split View — left holds all pre-rendered PDF panes; JS shows/hides them
            # instantly on tab click. Only the right (OCR text) panel is swapped via HTMX.
            Div(
                Div(*pdf_panes, cls="verification-left", id="verification-left"),
                OcrTextPanel(ocr_text),
                cls="verification-split",
            ),
            cls="verification-container animate-in workflow-content",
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
    return (
        Div(
            Div(
                Div(cls="vibe-batch-spinner"),
                H2(t("ocr.running_short"), cls="h4 font-semibold mb-2"),
                P(t("ocr.running"), cls="text-slate-500 mb-5"),
                cls="vibe-batch-processing-card",
            ),
            id="upload-progress-container",
            hx_get="/batch/ocr/run",
            hx_trigger="every 1s",
            hx_swap="outerHTML",
        ),
        WorkflowHeader("verify"),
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
        title = t("status.complete")
        title_style = "color: #166534;"
        fill_cls = "vibe-batch-progress-fill success"
        progress = 100
    else:
        icon = Div(cls="vibe-batch-spinner")
        title = t("status.processing_docs")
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


def BatchOriginControls() -> object:
    """Controls for reviewing optional batch preferential origin assumptions."""
    return Div(
        Input(type="hidden", name="check_origin", value="true"),
        Div(
            Div(
                Input(
                    type="checkbox",
                    id="batch-origin-auto-detect",
                    checked=True,
                    cls="form-check-input",
                    onchange=(
                        "var fields=document.getElementById('batch-origin-manual-fields');"
                        "var copy=document.getElementById('batch-origin-auto-copy');"
                        "var label=document.getElementById('batch-origin-status-label');"
                        "var box=document.getElementById('batch-origin-mode-box');"
                        "if(fields){fields.style.display=this.checked?'none':'';}"
                        "if(copy){copy.textContent=this.checked?'Untick to enter manually.':'Manual overrides are visible below.';}"
                        "if(label){label.textContent=this.checked?'Preferential origin check enabled':'Manual origin overrides enabled';}"
                        "if(box){box.setAttribute('style',this.checked?'background:#DCFCE7; border:1px solid #BBF7D0; border-radius:8px;':'background:#FEF9C3; border:1px solid #FDE68A; border-radius:8px;');}"
                    ),
                ),
                I(cls="bi bi-check-circle-fill", style="color:#166534; font-size:1rem;"),
                Span(
                    "Preferential origin check enabled",
                    id="batch-origin-status-label",
                    cls="fw-semibold text-slate-900",
                ),
                cls="d-flex align-items-center gap-2 mb-1",
            ),
            P(
                "Untick to enter manually.",
                id="batch-origin-auto-copy",
                cls="small text-slate-500 mb-0",
            ),
            cls="mb-3 p-3",
            id="batch-origin-mode-box",
            style="background:#DCFCE7; border:1px solid #BBF7D0; border-radius:8px;",
        ),
        P(
            "The system will infer agreement, target market, manufacturing location, proof type, and origin evidence from the uploaded documents when possible.",
            cls="small text-slate-500 mb-3",
        ),
        Div(
            Div(
                Label("Trade direction", cls="upload-context-label"),
                Select(
                    Option("Import into EU", value="import", selected=True),
                    Option("Export from EU", value="export"),
                    name="trade_direction",
                    cls="form-select",
                ),
                cls="col-md-6",
            ),
            Div(
                Label("Agreement override", cls="upload-context-label"),
                Input(
                    type="text",
                    name="trade_agreement",
                    placeholder="Leave blank to auto-detect",
                    cls="form-control",
                ),
                cls="col-md-6",
            ),
            Div(
                Label("Target market override", cls="upload-context-label"),
                Input(
                    type="text",
                    name="target_market",
                    placeholder="Leave blank to infer from destination",
                    cls="form-control",
                ),
                cls="col-md-6 mt-3",
            ),
            Div(
                Label("Manufacturing location override", cls="upload-context-label"),
                Input(
                    type="text",
                    name="manufacturing_location",
                    placeholder="Leave blank to infer from invoice/proof",
                    cls="form-control",
                ),
                cls="col-md-6 mt-3",
            ),
            cls="row g-3",
            id="batch-origin-manual-fields",
            style="display:none;",
        ),
        id="batch-origin-controls",
        cls="mt-3",
    )


def FileQueueList(session_id: str = ""):
    """Component rendering the entire queue of uploaded files."""
    files = list(get_session_batch_files(session_id or "legacy"))
    submit_disabled = len(files) == 0

    if not files:
        return Div(id="file-queue-container")

    return Div(
        Div(
            Div(
                Div(
                    H4(t("upload.uploaded_files"), cls="h6 font-bold mb-0 text-slate-900"),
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
                    BatchOriginControls(),
                    Div(
                        Button(
                            t("upload.start_processing"),
                            I(cls="bi bi-arrow-right ms-2"),
                            id="batch-submit-btn",
                            cls="vibe-btn-primary mt-4 ms-auto",
                            style="height: 40px; padding: 8px 16px; font-size: 14px; font-weight: 500; width: auto !important;",
                            disabled=submit_disabled,
                            hx_post="/batch/process",
                            hx_target="#batch-view",
                            hx_include="#batch-context-input, #batch-origin-controls input, #batch-origin-controls select",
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
                t("upload.select_files"),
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
    """Render the review table with progressive loading enabled via SSE.

    This immediately renders the table structure with skeleton rows for pending items,
    then uses Server-Sent Events to stream updates as items are processed in real-time.
    """
    total_items = job.total_items
    items = job.items if job.items else []
    is_processing = job.status == JobStatus.PROCESSING

    # Calculate initial progress
    processed_count = job.processed_items
    progress_pct = int((processed_count / max(total_items, 1)) * 100) if total_items > 0 else 0

    # Build summary section
    if is_processing:
        summary_section = Div(
            Div(cls="vibe-header-spinner"),
            Span(f"Processing items ({processed_count} of {total_items})...", cls="vibe-header-processing-text"),
            cls="d-flex align-items-center",
        )
    else:
        summary_section = ConfidenceSummary(items, job_id) if items else Span("No items", cls="text-slate-500 small")

    # Progress header content
    if is_processing:
        heading_text = "Processing items"
        progress_bar = Div(
            Div(
                cls="progress-bar-fill animated" if processed_count == 0 else "progress-bar-fill",
                style=f"width: {progress_pct}%; height: 8px;",
            ),
            cls="progress-bar-container w-100 mb-0",
        )
    else:
        heading_text = f"{total_items} items require review"
        progress_bar = None

    # SSE-powered progressive loading script
    sse_script = Script(f"""
(function() {{
    const jobId = '{job_id}';
    const isProcessing = {'true' if is_processing else 'false'};
    const totalItems = {total_items};
    
    if (!isProcessing) return; // Don't connect if already complete
    
    let eventSource = null;
    let reconnectAttempts = 0;
    const maxReconnectAttempts = 5;
    
    function connectSSE() {{
        eventSource = new EventSource(`/batch/stream/${{jobId}}`);
        
        eventSource.addEventListener('item', function(e) {{
            const data = JSON.parse(e.data);
            const item = data.item;
            const index = data.index;
            
            // Update AG Grid row data using the API
            if (window.reviewGridApi) {{
                const rowNode = window.reviewGridApi.getRowNode(index.toString());
                if (rowNode) {{
                    // Prepare the row data
                    const rowData = {{
                        select: item.approved || false,
                        description: item.description || '',
                        taric_code: item.taric_code || '',
                        clarification: item.resolution_status === 'resolved' ? 'Resolved' : (item.clarification || item.clarification_needed || ''),
                        classification_confidence: (item.classification_confidence || 'medium').toLowerCase(),
                        origin_country: item.origin_country || '—',
                        invoice_value: item.invoice_value,
                        duty_amount: item.duty_amount,
                        approved: item.approved || false,
                        idx: index
                    }};
                    
                    // Update the row
                    rowNode.setData(rowData);
                    
                    // Flash the row for visual feedback
                    window.reviewGridApi.flashCells({{ rowNodes: [rowNode] }});
                }}
            }}
        }});
        
        eventSource.addEventListener('progress', function(e) {{
            const data = JSON.parse(e.data);
            const processed = data.processed;
            const total = data.total;
            const percent = data.percent || Math.round((processed / total) * 100);
            const etaSeconds = data.eta_seconds;
            
            // Update progress bar
            const progressFill = document.querySelector('.progress-bar-fill');
            if (progressFill) {{
                progressFill.style.width = percent + '%';
                progressFill.classList.remove('animated');
            }}
            
            // Update processing status text
            const statusSpan = document.querySelector('.vibe-header-processing-text');
            if (statusSpan) {{
                statusSpan.textContent = `Processing items (${{processed}} of ${{total}})...`;
            }}
            
            // Update header count
            const headerTitle = document.querySelector('#review-heading');
            if (headerTitle) {{
                headerTitle.textContent = `Processing items`;
            }}
        }});
        
        eventSource.addEventListener('complete', function(e) {{
            eventSource.close();
            // Swap just the review table via htmx to show the complete state with export buttons
            htmx.ajax('GET', `/batch/review/${{jobId}}`, {{
                target: '#review-table-container',
                swap: 'outerHTML'
            }});
        }});

        eventSource.addEventListener('error', function(e) {{
            console.error('SSE error:', e);
            eventSource.close();

            // Attempt reconnection with exponential backoff
            if (reconnectAttempts < maxReconnectAttempts) {{
                const delay = Math.min(1000 * Math.pow(2, reconnectAttempts), 10000);
                reconnectAttempts++;
                setTimeout(connectSSE, delay);
            }}
        }});
    }}
    
    // Start SSE connection
    connectSSE();
    
    // Cleanup on page unload
    window.addEventListener('beforeunload', function() {{
        if (eventSource) {{
            eventSource.close();
        }}
    }});
}})();
""") if is_processing else None

    return Div(
        WorkflowHeader("review"),
        Div(
            Div(
                progress_bar if progress_bar else None,
                cls="p-4 border-bottom bg-slate-50/50" if progress_bar else None,
                id="review-table-header",
            ),
            Div(
                Div(
                    Div(
                        H3(heading_text, cls="h5 font-semibold mb-0 me-3", id="review-heading") if not is_processing else None,
                        Span("Summary:", cls="small fw-bold text-slate-700 me-2") if not is_processing else None,
                        summary_section,
                        cls="summary-bar-left",
                    ),
                    Div(
                        Button(
                            I(cls="bi bi-check-all me-1"),
                            t("batch.approve_selected"),
                            id="approve-selected-btn",
                            cls="vibe-approve-selected-btn",
                            disabled=True,
                            hx_post=f"/batch/item/{job_id}/approve-selected",
                            hx_target="#review-table-body",
                            hx_swap="outerHTML",
                            hx_include="[name='approve_idx']",
                        ) if not is_processing else None,
                        cls="summary-bar-right",
                    ),
                    cls="summary-bar",
                ),
                # AG Grid Table with progressive loading
                Div(
                    Div(id="review-ag-grid", cls="ag-theme-alpine", style="height: 100%; width: 100%;"),
                    Script(_build_review_grid_script(job_id, items, is_progressive=True)),
                    cls="flex-1 overflow-auto ag-grid-container",
                ),
                cls="vibe-batch-table-col",
            ),
            Div(id="detail-panel-container", style="display:none;"),
            cls="vibe-batch-review-layout",
        ),
        Script("""
            document.body.addEventListener('htmx:afterSwap', function(e) {
                if (e.detail.target && e.detail.target.id === 'detail-panel-container') {
                    setTimeout(function() {
                        if (window.reviewGridApi) window.reviewGridApi.sizeColumnsToFit();
                    }, 50);
                }
            });
        """),
        sse_script if sse_script else None,
        cls="review-table-card animate-in workflow-content",
        id="review-table-container",
    )


def render_batch_page(session_id: str = ""):
    return Div(
        WorkflowHeader("upload"),
        Div(
            Div(UploadZone(), id="upload-section"),
            FileQueueList(session_id=session_id),
            id="batch-view",
            cls="workflow-content",
        ),
        cls="batch-container animate-in",
    )
