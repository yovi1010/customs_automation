"""Screen 3 — packet differences: pick values, decide unknown documents."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from fasthtml.common import H1, A, Button, Details, Div, Form, Input, Label, P, Span, Strong, Summary
from fasthtml.core import to_xml

from app.i18n import get_lang, t
from app.pages.batch_flow.scan import humanize_fact_value, source_filename
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_busy_overlay,
    flow_click_only_attrs,
    flow_diffs_body_swap_attrs,
    flow_footer,
    flow_meta_bar,
    flow_packet_label,
    flow_root_guard_attrs,
    flow_step_request_attrs,
    flow_stepper,
    flow_styles,
)

# Seller/buyer can be typed on the draft; missing cards stay visible.
DRAFT_DEFERRED_MISSING_FIELD_KEYS: frozenset[str] = frozenset(
    {"party.seller", "party.buyer"}
)


@dataclass(frozen=True)
class UnknownDocumentCard:
    """One unresolved document shown on the diffs screen."""

    document_id: str
    filename: str
    chosen_role: str = ""


def _fill_flow_template(key: str, **kwargs: object) -> str:
    """Fill a locale template without crashing on braces inside values."""

    text = t(key)
    values = {name: str(value) for name, value in kwargs.items()}
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        filled = text
        for name, value in values.items():
            filled = filled.replace("{" + name + "}", value)
        return filled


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
            A(f"{source_filename(raw_name)}{page_suffix}",
              href=f"/batch/flow/file/{source.source_file_id}/preview",
              hx_get=f"/batch/flow/file/{source.source_file_id}/preview",
              hx_target="#flow-modal", hx_swap="innerHTML")
            if getattr(source, "source_file_id", "") else f"{source_filename(raw_name)}{page_suffix}",
            cls="doc",
        ),
        Div(humanize_fact_value(getattr(source, "value_text", "")) or "—", cls="val"),
        Div(t("flow.diffs_calculated_weight"), cls="flow-muted")
        if getattr(source, "calculated", False) else None,
        Div(t("flow.diffs_exporter_role"), cls="flow-muted")
        if getattr(source, "evidence_role", "") == "party.exporter" else None,
        Div(f"„{getattr(source, 'excerpt', '')}“", cls="quote")
        if getattr(source, "excerpt", "")
        else None,
        cls=f"flow-src-card{' is-suggested' if suggested else ''}",
    )


def _source_chip(source: object) -> object:
    """Render one compact, previewable source reference for a candidate."""

    raw_name = str(getattr(source, "source_document", "") or "")
    pages = list(getattr(source, "page_range", None) or [])
    page_suffix = f" · {t('flow.diffs_page')} {pages[0]}" if pages else ""
    label = f"{source_filename(raw_name)}{page_suffix}"
    file_id = getattr(source, "source_file_id", "")
    if not file_id:
        return Span(label, cls="flow-source-chip")
    return A(
        label,
        href=f"/batch/flow/file/{file_id}/preview",
        hx_get=f"/batch/flow/file/{file_id}/preview",
        hx_target="#flow-modal",
        hx_swap="innerHTML",
        cls="flow-source-chip",
    )


def _choice_row(
    job_id: str,
    field_item: object,
    option: object,
    sources: list[object],
) -> object:
    """Render a decision-first candidate row with compact source evidence."""

    field_key = str(getattr(field_item, "field_key", ""))
    value_text = humanize_fact_value(getattr(option, "value_text", ""))
    selected = humanize_fact_value(getattr(field_item, "selected_value", "")) == value_text
    suggested = bool(getattr(option, "suggested", False))
    option_note = _localize_option_note(str(getattr(option, "note", "") or ""))
    excerpt = next(
        (
            str(getattr(source, "excerpt", "") or "").strip()
            for source in sources
            if str(getattr(source, "excerpt", "") or "").strip()
        ),
        "",
    )
    technical_value = bool(re.search(r"\d", value_text)) and not bool(
        re.search(r"\s", value_text)
    )
    input_attrs: dict[str, object] = {
        "type": "radio",
        "name": f"pick-{field_key}",
        "cls": "flow-radio",
        "aria_label": _fill_flow_template("flow.diffs_use_value", value=value_text),
        "hx_post": f"/batch/flow/{job_id}/diffs/pick",
        "hx_trigger": "change",
        "hx_vals": json.dumps({"field_key": field_key, "value": value_text}),
        **flow_diffs_body_swap_attrs(),
    }
    if selected:
        input_attrs["checked"] = True
    return Label(
        Input(**input_attrs),
        Div(
            Div(
                Strong(
                    value_text or "—",
                    cls="flow-choice-value",
                    data_technical="true" if technical_value else None,
                ),
                Span(t("flow.diffs_suggested"), cls="flow-suggestion-badge")
                if suggested
                else None,
                cls="flow-choice-value-row",
            ),
            Div(*(_source_chip(source) for source in sources), cls="flow-choice-sources"),
            P(f"„{excerpt}“", cls="flow-choice-quote") if excerpt else None,
            Div(
                option_note,
                cls="flow-choice-note",
            )
            if option_note
            else None,
            cls="flow-choice-content",
        ),
        cls=f"flow-choice{' is-picked' if selected else ''}",
    )


def _manual_value_form(job_id: str, field_item: object) -> object:
    """Submit an explicit correction through the existing audited pick route."""
    return Div(Details(
        Summary(t("flow.diffs_manual_value")),
        Form(
            Input(type="hidden", name="field_key", value=getattr(field_item, "field_key", "")),
            Label(t("flow.diffs_manual_value"), Input(name="value", required=True,
                  value=getattr(field_item, "selected_value", ""), cls="flow-text")),
            Button(t("flow.diffs_save_value"), type="submit", cls="flow-btn flow-btn-secondary"),
            hx_post=f"/batch/flow/{job_id}/diffs/pick",
            style="display:grid;gap:8px;max-width:440px;margin-top:12px",
            **flow_diffs_body_swap_attrs(),
        ),
        P(t("flow.diffs_unresolved_note"), cls="flow-muted"),
        cls="flow-pad",
    ), _decision_status(field_item))


def _decision_status(field_item: object, *, oob: bool = False) -> object:
    key = str(getattr(field_item, "field_key", ""))
    value = str(getattr(field_item, "selected_value", ""))
    return Div(
        P(_fill_flow_template("flow.diffs_decision_saved", value=value), cls="flow-pad") if value else None,
        id="flow-decision-" + hashlib.sha256(key.encode()).hexdigest()[:16],
        role="status", **({"hx_swap_oob": "innerHTML"} if oob else {}),
    )


def _conflict_card(job_id: str, field_item: object) -> object:
    label = _field_label(field_item)
    sources = list(getattr(field_item, "sources", ()) or ())
    options = list(getattr(field_item, "options", ()) or ())
    singleton = len(options) <= 1
    role_review = getattr(field_item, "review_reason", "") == "party_role_confirmation"
    reason = str(getattr(field_item, "review_reason", ""))
    note_key = {
        "party_role_confirmation": "flow.diffs_party_role_note",
        "weight_source_gap": "flow.diffs_weight_source_gap",
        "weight_mismatch": "flow.diffs_weight_integrity",
        "weight_scope_mismatch": "flow.diffs_weight_scope",
        "package_total_mismatch": "flow.diffs_weight_sum",
    }.get(reason, "flow.diffs_confirm_note" if singleton else "flow.diffs_review_note")
    note = (
        P(
            t(note_key),
            cls="flow-pad",
            style="padding-top:0;margin:0 0 8px",
        )
        if singleton or role_review
        else None
    )
    return Div(
        Div(
            Strong(
                _fill_flow_template("flow.diffs_confirm_title", field=label)
                if singleton or role_review
                else label,
                cls="flow-conflict-title",
            ),
            Span(
                _fill_flow_template("flow.diffs_choice_count", count=len(options)),
                cls="flow-conflict-count",
            )
            if len(options) > 1
            else None,
            cls="flow-conflict-h",
        ),
        note,
        *(Div(
            _choice_row(
                job_id,
                field_item,
                option,
                [
                    source
                    for source in sources
                    if getattr(source, "option_id", "")
                    == getattr(option, "option_id", "")
                ],
            ),
            cls="flow-diff-option",
        ) for option in options),
        Div(*(_source_card(source) for source in sources if not getattr(source, "option_id", "")), cls="flow-compare"),
        _manual_value_form(job_id, field_item),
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
    return _fill_flow_template(
        "flow.diffs_match_source", source=", ".join(documents)
    )


def _matched_row(field_item: object) -> object:
    value = humanize_fact_value(
        getattr(field_item, "selected_value", "") or getattr(field_item, "agreed_value", "")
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


def _missing_card(
    job_id: str,
    field_item: object,
    *,
    origin_explicitly_unknown: bool = False,
) -> object:
    label = _field_label(field_item)
    field_key = str(getattr(field_item, "field_key", "") or "")
    origin_ux = None
    reviewer_origin = field_key == "country.origin_country" and bool(
        getattr(field_item, "selected_value", "")
    ) and not origin_explicitly_unknown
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
                (
                    t("flow.diffs_origin_unknown_saved")
                    if origin_explicitly_unknown
                    else t("flow.diffs_origin_saved")
                    if saved
                    else ""
                ),
                cls="flow-muted",
                style="margin:8px 0 0",
                id="flow-diffs-origin-status",
            ),
            Button(
                t("flow.diffs_origin_unknown_action"),
                type="button",
                cls="flow-btn flow-btn-secondary",
                style="margin-top:8px",
                hx_post=f"/batch/flow/{job_id}/diffs/origin/unknown",
                hx_target="#flow-diffs-origin-status",
                hx_swap="none",
                **flow_click_only_attrs(),
            ),
            cls="flow-pad",
            style="padding-top:0",
        )
    return Div(
        Div(
            flow_badge(label if reviewer_origin else f"{t('flow.diffs_missing_badge')} · {label}",
                       "warn" if reviewer_origin else "err"),
            Strong(t("flow.diffs_reviewer_origin_title") if reviewer_origin
                   else _fill_flow_template("flow.diffs_missing_title", field=label)),
            cls="flow-conflict-h",
        ),
        P(
            t("flow.diffs_reviewer_origin_note" if reviewer_origin else _missing_note_key(field_item)),
            cls="flow-pad",
            style="padding-top:0;margin:0",
        ),
        origin_ux,
        _manual_value_form(job_id, field_item) if field_key != "country.origin_country" else None,
        cls="flow-card",
        style="overflow:hidden",
    )


def _missing_note_key(field_item: object) -> str:
    reason = getattr(field_item, "review_reason", "")
    if reason in {"origin_evidence_truncated", "invoice_extraction_incomplete"}:
        return f"flow.diffs_{reason}"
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
        input_attrs: dict[str, object] = {
            "type": "radio",
            "name": f"unknown-{card.document_id}",
            "cls": "flow-radio",
            "hx_post": f"/batch/flow/{job_id}/document/{card.document_id}/role",
            "hx_trigger": "change",
            "hx_vals": json.dumps({"role": role}),
            **flow_diffs_body_swap_attrs(),
        }
        if checked:
            input_attrs["checked"] = True
        return Label(
            Input(**input_attrs),
            Div(
                Div(t(title_key), style="font-weight:600;color:#0F172A"),
                Div(t(note_key), cls="flow-muted", style="font-size:12px"),
            ),
            cls=f"flow-choice{' is-picked' if checked else ''}",
        )

    return Div(
        Div(
            flow_badge(t("flow.diffs_document_badge"), "warn"),
            Strong(
                _fill_flow_template(
                    "flow.diffs_unknown_title", filename=card.filename
                )
            ),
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


def _is_displayed_missing(field_item: object) -> bool:
    """Return whether a missing field should appear as a diffs card.

    Optional logistics (gross/net/packages) stay off the diffs list when the
    packet already has another commercial measurement. They remain editable on
    the draft.
    """

    status = str(getattr(field_item, "status", "") or "")
    if status != "missing":
        return False
    return bool(getattr(field_item, "required", True))


def _missing_field_blocks_draft(
    field_item: object,
    *,
    origin_explicitly_unknown: bool = False,
) -> bool:
    """Return whether a missing diffs card must be filled before To-draft."""

    status = str(getattr(field_item, "status", "") or "")
    if status != "missing":
        return False
    if not bool(getattr(field_item, "required", True)):
        return False
    key = str(getattr(field_item, "field_key", "") or "")
    if key in DRAFT_DEFERRED_MISSING_FIELD_KEYS:
        return False
    if key == "country.origin_country" and origin_explicitly_unknown:
        return False
    if str(getattr(field_item, "selected_value", "") or "").strip():
        return False
    if str(getattr(field_item, "agreed_value", "") or "").strip():
        return False
    return True


def _unresolved_diff_fields(
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    origin_explicitly_unknown: bool = False,
) -> list[object]:
    """Return mismatch/missing/unknown items that still need a reviewer choice."""

    fields = list(getattr(matrix, "fields", ()) or ())
    mismatches = [f for f in fields if getattr(f, "status", "") == "mismatch"]
    pending_unknown = [
        card
        for card in unknown_documents
        if str(getattr(card, "chosen_role", "") or "") not in {"ignore", "support"}
    ]
    return [
        f
        for f in mismatches
        if not str(getattr(f, "selected_value", "") or "").strip()
    ] + [
        f
        for f in fields
        if _missing_field_blocks_draft(
            f, origin_explicitly_unknown=origin_explicitly_unknown
        )
    ] + pending_unknown


def _diffs_resolution_progress(
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    origin_explicitly_unknown: bool = False,
) -> tuple[int, int]:
    """Return resolved and total decisions represented by the footer."""

    fields = list(getattr(matrix, "fields", ()) or ())
    review_fields = [
        field
        for field in fields
        if str(getattr(field, "status", "") or "") == "mismatch"
        or (
            str(getattr(field, "status", "") or "") == "missing"
            and bool(getattr(field, "required", True))
            and str(getattr(field, "field_key", "") or "")
            not in DRAFT_DEFERRED_MISSING_FIELD_KEYS
        )
    ]
    resolved_fields = sum(
        bool(
            str(getattr(field, "selected_value", "") or "").strip()
            or str(getattr(field, "agreed_value", "") or "").strip()
            or (
                origin_explicitly_unknown
                and str(getattr(field, "field_key", "") or "")
                == "country.origin_country"
            )
        )
        for field in review_fields
    )
    resolved_documents = sum(
        str(getattr(card, "chosen_role", "") or "") in {"ignore", "support"}
        for card in unknown_documents
    )
    return (
        resolved_fields + resolved_documents,
        len(review_fields) + len(unknown_documents),
    )


def _diffs_footer_bar(
    job_id: str,
    unresolved: list[object],
    *,
    resolved: int = 0,
    total: int = 0,
) -> object:
    """Sticky diffs footer with the To-draft control."""

    button_attrs: dict[str, object] = {
        "type": "button",
        "cls": "flow-btn flow-btn-primary",
    }
    if unresolved:
        button_attrs["disabled"] = True
        button_attrs["title"] = t("flow.diffs_to_draft_blocked")
    else:
        button_attrs.update(
            {
                "hx_post": f"/batch/flow/{job_id}/proceed",
                "hx_vals": '{"mode": "resolve"}',
                "hx_include": "#flow-origin-country",
                "hx_target": "#flow-root",
                "hx_swap": "outerHTML",
                **flow_click_only_attrs(),
                **flow_step_request_attrs(),
            }
        )
    return flow_footer(
        Span(
            _fill_flow_template(
                "flow.diffs_footer_progress",
                resolved=resolved,
                total=total,
            )
            if total
            else t("flow.diffs_footer_hint"),
            cls="flow-hint flow-footer-progress",
        ),
        Div(cls="flow-spacer"),
        A(
            t("flow.diffs_back"),
            href="/batch/flow/scan",
            cls="flow-btn flow-btn-secondary",
            style="text-decoration:none",
        ),
        Button(t("flow.diffs_to_draft"), **button_attrs),
    )


def origin_pick_status_partial(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    origin_explicitly_unknown: bool = False,
    message: str | None = None,
) -> str:
    """Return top-level OOB nodes that refresh origin status and the footer.

    HTMX 2 only applies ``hx-swap-oob`` on top-level response elements.
    Nested OOB inside a status div never enabled To-draft after typing an
    ISO code. The origin input uses ``hx-swap="none"`` so the focused field
    is not replaced.
    """

    resolved, total = _diffs_resolution_progress(
        matrix,
        unknown_documents,
        origin_explicitly_unknown=origin_explicitly_unknown,
    )
    footer = Div(
        _diffs_footer_bar(
            job_id,
            _unresolved_diff_fields(
                matrix,
                unknown_documents,
                origin_explicitly_unknown=origin_explicitly_unknown,
            ),
            resolved=resolved,
            total=total,
        ),
        id="flow-diffs-footer",
        hx_swap_oob="outerHTML",
    )
    status = P(
        (
            message
            if message is not None
            else t("flow.diffs_origin_unknown_saved")
            if origin_explicitly_unknown
            else t("flow.diffs_origin_saved")
        ),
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
    *,
    origin_explicitly_unknown: bool = False,
) -> object:
    """Render the diffs questions partial (conflict cards, matched list).

    Args:
        job_id: Batch job identifier.
        matrix: ``PacketComparisonMatrix`` with current selections.
        unknown_documents: Unrecognized documents awaiting a role choice.
        error_message: Optional reviewer-facing error kept inside the body.

    Returns:
        FastHTML div with id ``flow-diffs-body`` for HTMX innerHTML swaps.
        The footer is a sibling on the page so a bad pick cannot remove it.
    """

    fields = list(getattr(matrix, "fields", ()) or ())
    corrected = [f for f in fields if getattr(f, "selected_value", "")]
    pending = [f for f in fields if not getattr(f, "selected_value", "")]
    mismatches = [f for f in pending if getattr(f, "status", "") == "mismatch"]
    missing = [f for f in pending if _is_displayed_missing(f)]
    matched = [f for f in pending if getattr(f, "status", "") == "match"]
    unchecked = [f for f in pending if getattr(f, "status", "") == "not_checked" and getattr(f, "sources", ())]
    reviews = [f for f in mismatches if getattr(f, "review_reason", "")]
    difference_count = len(mismatches) - len(reviews)

    summary_badges = Div(
        flow_badge(
            _fill_flow_template("flow.diffs_count_diffs", count=difference_count),
            "warn",
        ),
        flow_badge(_fill_flow_template("flow.diffs_count_review", count=len(reviews)), "warn") if reviews else None,
        flow_badge(
            _fill_flow_template("flow.diffs_count_missing", count=len(missing)),
            "err",
        ),
        flow_badge(
            _fill_flow_template("flow.diffs_count_matched", count=len(matched)),
            "ok",
        ),
        flow_badge(
            _fill_flow_template(
                "flow.diffs_count_unknown", count=len(unknown_documents)
            ),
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

    stage = Div(
        H1(
            _fill_flow_template(
                "flow.diffs_title",
                diffs=difference_count,
                missing=len(missing),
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
            *(
                _missing_card(
                    job_id,
                    field_item,
                    origin_explicitly_unknown=origin_explicitly_unknown,
                )
                for field_item in missing
            ),
            matched_section,
            Details(
                Summary(t("flow.diffs_corrections_title")),
                *(Div(Strong(_field_label(f)), P(f.selected_value, cls="flow-mono"),
                      P(t("flow.diffs_origin_saved")) if f.field_key == "country.origin_country" else None,
                      Div(*(_source_card(s) for s in f.sources), cls="flow-compare"),
                      _manual_value_form(job_id, f)) for f in corrected),
                cls="flow-card flow-pad",
            ) if corrected else None,
            Details(
                Summary(t("flow.diffs_unchecked_title")),
                P(t("flow.diffs_unchecked_note")),
                *(Div(Strong(_field_label(f)), Div(*(_source_card(s) for s in f.sources), cls="flow-compare"),
                      _manual_value_form(job_id, f)) for f in unchecked),
                cls="flow-card flow-pad",
            ) if unchecked else None,
            cls="flow-stack",
        ),
        Div(
            Div(P(error_message), cls="flow-banner flow-banner-err")
            if error_message
            else None,
            id="flow-diffs-error",
        ),
        cls="flow-stage",
    )
    return Div(stage, Div(id="flow-modal"), id="flow-diffs-body", **flow_root_guard_attrs())


def render_flow_diffs_footer(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    origin_explicitly_unknown: bool = False,
    oob: bool = False,
) -> object:
    """Render the Diffs footer as a sibling of ``#flow-diffs-body``."""

    unresolved = _unresolved_diff_fields(
        matrix,
        unknown_documents,
        origin_explicitly_unknown=origin_explicitly_unknown,
    )
    resolved, total = _diffs_resolution_progress(
        matrix,
        unknown_documents,
        origin_explicitly_unknown=origin_explicitly_unknown,
    )
    attrs: dict[str, object] = {"id": "flow-diffs-footer"}
    if oob:
        attrs["hx_swap_oob"] = "outerHTML"
    return Div(
        _diffs_footer_bar(
            job_id,
            unresolved,
            resolved=resolved,
            total=total,
        ),
        **attrs,
    )


def render_flow_diffs_pick_html(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    origin_explicitly_unknown: bool = False,
    error_message: str = "",
) -> str:
    """Return OOB footer and error nodes; leave the questions in the browser.

    HTMX ``hx-swap="none"`` still applies out-of-band swaps. Replacing
    ``#flow-diffs-body`` is how the screen went blank after a radio click.
    """

    error = Div(
        Div(P(error_message), cls="flow-banner flow-banner-err")
        if error_message
        else None,
        id="flow-diffs-error",
        hx_swap_oob="innerHTML",
    )
    return to_xml(
        render_flow_diffs_footer(
            job_id,
            matrix,
            unknown_documents,
            origin_explicitly_unknown=origin_explicitly_unknown,
            oob=True,
        )
    ) + to_xml(error) + "".join(to_xml(_decision_status(field, oob=True))
        for field in getattr(matrix, "fields", ()) if getattr(field, "selected_value", "")
        and getattr(field, "field_key", "") != "country.origin_country")


def render_flow_diffs_page(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    origin_explicitly_unknown: bool = False,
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
        render_flow_diffs_body(
            job_id,
            matrix,
            unknown_documents,
            origin_explicitly_unknown=origin_explicitly_unknown,
        ),
        render_flow_diffs_footer(
            job_id,
            matrix,
            unknown_documents,
            origin_explicitly_unknown=origin_explicitly_unknown,
        ),
        flow_busy_overlay(),
        id="flow-root",
        **flow_root_guard_attrs(),
    )
