"""Screen 3 — packet differences: pick values, decide unknown documents."""

from __future__ import annotations

import re
from dataclasses import dataclass

from fasthtml.common import H1, A, Button, Details, Div, Input, Label, P, Span, Strong, Summary
from fasthtml.core import to_xml

from app.i18n import get_lang, t
from app.pages.batch_flow.scan import humanize_fact_value, source_filename
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_busy_overlay,
    flow_diffs_body_swap_attrs,
    flow_footer,
    flow_meta_bar,
    flow_packet_label,
    flow_step_request_attrs,
    flow_stepper,
    flow_styles,
)


@dataclass(frozen=True)
class UnknownDocumentCard:
    """One unresolved document shown on the diffs screen."""

    document_id: str
    filename: str
    chosen_role: str = "ignore"


def _field_label(field_item: object) -> str:
    lang = get_lang()
    return str(
        getattr(field_item, "label_bg", "")
        if lang == "bg"
        else getattr(field_item, "label_en", "")
    )


def _source_card(source: object) -> object:
    raw_name = str(getattr(source, "source_document", "") or "")
    pages = list(getattr(source, "page_range", None) or [])
    page_suffix = f" · {t('flow.diffs_page')} {pages[0]}" if pages else ""
    suggested = bool(getattr(source, "suggested", False))
    return Div(
        Div(
            f"{source_filename(raw_name)}{page_suffix}",
            cls="doc",
        ),
        Div(humanize_fact_value(getattr(source, "value_text", "")) or "—", cls="val"),
        Div(f"„{getattr(source, 'excerpt', '')}“", cls="quote")
        if getattr(source, "excerpt", "")
        else None,
        cls=f"flow-src-card{' is-suggested' if suggested else ''}",
    )


def _choice_row(job_id: str, field_item: object, option: object) -> object:
    field_key = str(getattr(field_item, "field_key", ""))
    value_text = humanize_fact_value(getattr(option, "value_text", ""))
    selected = humanize_fact_value(getattr(field_item, "selected_value", "")) == value_text
    suggested = bool(getattr(option, "suggested", False))
    source_docs = ", ".join(getattr(option, "source_documents", ()) or ())
    source_line = source_docs
    if suggested:
        source_line = f"{source_docs} · {t('flow.diffs_suggested')}"
    option_note = _localize_option_note(str(getattr(option, "note", "") or ""))
    return Label(
        Input(
            type="radio",
            name=f"pick-{field_key}",
            cls="flow-radio",
            checked=selected,
            hx_post=f"/batch/flow/{job_id}/diffs/pick",
            hx_vals=(
                '{"field_key": "' + field_key.replace('"', "") + '", '
                '"value": "' + value_text.replace('"', "'") + '"}'
            ),
            hx_include="#flow-origin-country",
            **flow_diffs_body_swap_attrs(),
        ),
        Div(
            Div(
                t("flow.diffs_use_value").format(value=value_text),
                style="font-weight:600;color:#0F172A",
            ),
            Div(source_line, cls="flow-muted", style="font-size:12px"),
            Div(
                option_note,
                cls="flow-muted",
                style="font-size:12px;margin-top:4px",
            )
            if option_note
            else None,
        ),
        cls=f"flow-choice{' is-picked' if selected else ''}",
    )


def _conflict_card(job_id: str, field_item: object) -> object:
    label = _field_label(field_item)
    sources = list(getattr(field_item, "sources", ()) or ())
    options = list(getattr(field_item, "options", ()) or ())
    singleton = len(options) <= 1
    title_key = "flow.diffs_confirm_title" if singleton else "flow.diffs_conflict_title"
    note = (
        P(
            t("flow.diffs_confirm_note"),
            cls="flow-pad",
            style="padding-top:0;margin:0 0 8px",
        )
        if singleton
        else None
    )
    return Div(
        Div(
            flow_badge(label, "warn"),
            Strong(t(title_key).format(field=label)),
            cls="flow-conflict-h",
        ),
        note,
        Div(*(_source_card(source) for source in sources[:3]), cls="flow-compare"),
        *(_choice_row(job_id, field_item, option) for option in options),
        cls="flow-card",
        style="overflow:hidden",
    )


def _matched_source_label(field_item: object) -> str:
    sources = list(getattr(field_item, "sources", ()) or ())
    if not sources:
        return ""
    documents = []
    seen: set[str] = set()
    for source in sources[:3]:
        document = str(getattr(source, "source_document", "") or "").strip()
        if not document or document in seen:
            continue
        seen.add(document)
        documents.append(document)
    if not documents:
        return ""
    return t("flow.diffs_match_source").format(source=", ".join(documents))


def _matched_row(field_item: object) -> object:
    value = humanize_fact_value(
        getattr(field_item, "agreed_value", "")
        or (
            getattr(field_item, "sources")[0].value_text
            if getattr(field_item, "sources", None)
            else ""
        )
    )
    source_label = _matched_source_label(field_item)
    return Div(
        Span(_field_label(field_item)),
        Div(
            Span(value, cls="flow-mono"),
            Span(source_label, cls="flow-matched-source") if source_label else None,
            cls="flow-matched-meta",
        ),
        flow_badge(t("flow.diffs_match_badge"), "ok"),
        cls="flow-matched",
    )


_DOCUMENTS_NOTE_RE = re.compile(r"^Supported by (\d+) documents\.$")


def _localize_option_note(note: str) -> str:
    """Map known English comparison notes; hide unrecognized English."""

    raw = str(note or "").strip()
    if not raw:
        return ""
    if raw == "Supported by the primary invoice.":
        return t("flow.diffs_note_primary")
    match = _DOCUMENTS_NOTE_RE.match(raw)
    if match:
        return t("flow.diffs_note_documents").format(count=match.group(1))
    if raw == "May be a larger consignment total than this order.":
        return t("flow.diffs_note_consignment")
    return ""


def _missing_card(job_id: str, field_item: object) -> object:
    label = _field_label(field_item)
    field_key = str(getattr(field_item, "field_key", "") or "")
    origin_ux = None
    if field_key == "country.origin_country":
        saved = str(
            getattr(field_item, "selected_value", "")
            or getattr(field_item, "agreed_value", "")
            or ""
        ).strip()
        origin_ux = Div(
            Input(
                cls="flow-text",
                id="flow-origin-country",
                name="origin_country",
                value=saved,
                placeholder="TR",
                autocomplete="off",
                spellcheck="false",
                hx_post=f"/batch/flow/{job_id}/diffs/pick",
                hx_trigger="input changed delay:400ms, blur",
                hx_vals='{"field_key": "country.origin_country"}',
                hx_include="this",
                hx_target="#flow-diffs-origin-status",
                hx_swap="none",
            ),
            P(
                t("flow.diffs_origin_saved") if saved else "",
                cls="flow-muted",
                style="margin:8px 0 0",
                id="flow-diffs-origin-status",
            ),
            cls="flow-pad",
            style="padding-top:0",
        )
    return Div(
        Div(
            flow_badge(f"{t('flow.diffs_missing_badge')} · {label}", "err"),
            Strong(t("flow.diffs_missing_title").format(field=label)),
            cls="flow-conflict-h",
        ),
        P(
            t(_missing_note_key(field_item)),
            cls="flow-pad",
            style="padding-top:0;margin:0",
        ),
        origin_ux,
        cls="flow-card",
        style="overflow:hidden",
    )


def _missing_note_key(field_item: object) -> str:
    field_key = str(getattr(field_item, "field_key", "") or "")
    return {
        "invoice.total_amount": "flow.diffs_missing_note_invoice",
        "package.gross_weight": "flow.diffs_missing_note_gross_weight",
        "package.net_weight": "flow.diffs_missing_note_net_weight",
        "package.package_count": "flow.diffs_missing_note_packages",
        "country.origin_country": "flow.diffs_missing_note_origin",
    }.get(field_key, "flow.diffs_missing_note")


def _unknown_document_card(job_id: str, card: UnknownDocumentCard) -> object:
    def role_choice(role: str, title_key: str, note_key: str) -> object:
        checked = card.chosen_role == role
        return Label(
            Input(
                type="radio",
                name=f"unknown-{card.document_id}",
                cls="flow-radio",
                checked=checked,
                hx_post=f"/batch/flow/{job_id}/document/{card.document_id}/role",
                hx_vals='{"role": "' + role + '"}',
                **flow_diffs_body_swap_attrs(),
            ),
            Div(
                Div(t(title_key), style="font-weight:600;color:#0F172A"),
                Div(t(note_key), cls="flow-muted", style="font-size:12px"),
            ),
            cls=f"flow-choice{' is-picked' if checked else ''}",
        )

    return Div(
        Div(
            flow_badge(t("flow.diffs_document_badge"), "warn"),
            Strong(t("flow.diffs_unknown_title").format(filename=card.filename)),
            cls="flow-conflict-h",
        ),
        Div(
            P(t("flow.diffs_unknown_note")),
            role_choice(
                "ignore",
                "flow.diffs_unknown_ignore",
                "flow.diffs_unknown_ignore_note",
            ),
            role_choice(
                "support",
                "flow.diffs_unknown_support",
                "flow.diffs_unknown_support_note",
            ),
            cls="flow-pad",
            style="padding-top:0",
        ),
        cls="flow-card",
        style="overflow:hidden",
    )


def _unresolved_diff_fields(matrix: object) -> list[object]:
    """Return mismatch/missing fields that still need a reviewer value."""

    fields = list(getattr(matrix, "fields", ()) or ())
    mismatches = [f for f in fields if getattr(f, "status", "") == "mismatch"]
    missing = [
        f
        for f in fields
        if getattr(f, "status", "") == "missing" and getattr(f, "required", True)
    ]
    return [
        f
        for f in mismatches
        if not str(getattr(f, "selected_value", "") or "").strip()
    ] + [
        f
        for f in missing
        if not str(getattr(f, "selected_value", "") or "").strip()
        and not str(getattr(f, "agreed_value", "") or "").strip()
    ]


def _diffs_footer_bar(job_id: str, unresolved: list[object]) -> object:
    """Sticky diffs footer with the To-draft control."""

    return flow_footer(
        Span(t("flow.diffs_footer_hint"), cls="flow-hint"),
        Div(cls="flow-spacer"),
        A(
            t("flow.diffs_back"),
            href="/batch/flow/scan",
            cls="flow-btn flow-btn-secondary",
            style="text-decoration:none",
        ),
        Button(
            t("flow.diffs_to_draft"),
            cls="flow-btn flow-btn-primary",
            disabled=bool(unresolved),
            title=t("flow.diffs_to_draft_blocked") if unresolved else "",
            hx_post=f"/batch/flow/{job_id}/proceed",
            hx_vals='{"mode": "resolve"}',
            hx_include="#flow-origin-country",
            hx_target="#flow-root",
            hx_swap="outerHTML",
            **flow_step_request_attrs(),
        ),
    )


def origin_pick_status_partial(
    job_id: str,
    matrix: object,
    *,
    message: str | None = None,
) -> str:
    """Return top-level OOB nodes that refresh origin status and the footer.

    HTMX 2 only applies ``hx-swap-oob`` on top-level response elements.
    Nested OOB inside a status div never enabled To-draft after typing an
    ISO code. The origin input uses ``hx-swap="none"`` so the focused field
    is not replaced.
    """

    footer = Div(
        _diffs_footer_bar(job_id, _unresolved_diff_fields(matrix)),
        id="flow-diffs-footer",
        hx_swap_oob="outerHTML",
    )
    status = P(
        message if message is not None else t("flow.diffs_origin_saved"),
        cls="flow-muted",
        style="margin:8px 0 0",
        id="flow-diffs-origin-status",
        hx_swap_oob="outerHTML",
    )
    return to_xml(footer) + to_xml(status)


def render_flow_diffs_body(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    error_message: str = "",
) -> object:
    """Render the diffs body partial (conflict cards, matched list, footer).

    Args:
        job_id: Batch job identifier.
        matrix: ``PacketComparisonMatrix`` with current selections.
        unknown_documents: Unrecognized documents awaiting a role choice.
        error_message: Optional reviewer-facing error kept inside the body.

    Returns:
        FastHTML div with id ``flow-diffs-body`` for HTMX swaps.
    """

    fields = list(getattr(matrix, "fields", ()) or ())
    mismatches = [f for f in fields if getattr(f, "status", "") == "mismatch"]
    missing = [
        f
        for f in fields
        if getattr(f, "status", "") == "missing" and getattr(f, "required", True)
    ]
    matched = [f for f in fields if getattr(f, "status", "") == "match"]
    unresolved = _unresolved_diff_fields(matrix)

    summary_badges = Div(
        flow_badge(
            t("flow.diffs_count_diffs").format(count=len(mismatches)),
            "warn",
        ),
        flow_badge(
            t("flow.diffs_count_missing").format(count=len(missing)),
            "err",
        ),
        flow_badge(
            t("flow.diffs_count_matched").format(count=len(matched)),
            "ok",
        ),
        flow_badge(
            t("flow.diffs_count_unknown").format(count=len(unknown_documents)),
            "warn",
        )
        if unknown_documents
        else None,
        style="display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap",
    )

    matched_section = (
        Details(
            Summary(t("flow.diffs_matched_title"), cls="flow-label"),
            *(_matched_row(field_item) for field_item in matched),
            cls="flow-card flow-pad flow-details",
        )
        if matched
        else None
    )

    footer = Div(
        _diffs_footer_bar(job_id, unresolved),
        id="flow-diffs-footer",
    )

    return Div(
        Div(
            H1(
                t("flow.diffs_title").format(
                    diffs=len(mismatches), missing=len(missing)
                )
            ),
            P(t("flow.diffs_lead"), cls="flow-lead"),
            summary_badges,
            Div(
                *(
                    _unknown_document_card(job_id, card)
                    for card in unknown_documents
                ),
                *(_conflict_card(job_id, field_item) for field_item in mismatches),
                *(_missing_card(job_id, field_item) for field_item in missing),
                matched_section,
                cls="flow-stack",
            ),
            Div(
                Div(P(error_message), cls="flow-banner flow-banner-err")
                if error_message
                else None,
                id="flow-diffs-error",
            ),
            cls="flow-stage",
        ),
        footer,
        id="flow-diffs-body",
    )


def render_flow_diffs_page(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
) -> object:
    """Render the full diffs screen (screen 3).

    Args:
        job_id: Batch job identifier.
        matrix: Comparison matrix with current selections.
        unknown_documents: Unrecognized documents awaiting a role choice.

    Returns:
        FastHTML element tree.
    """

    return Div(
        flow_styles(),
        flow_meta_bar(packet_label=flow_packet_label(job_id=job_id)),
        flow_stepper("diffs"),
        render_flow_diffs_body(job_id, matrix, unknown_documents),
        flow_busy_overlay(),
        id="flow-root",
    )
