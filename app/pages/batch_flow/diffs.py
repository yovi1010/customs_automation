"""Screen 3 — packet differences: pick values, decide unknown documents."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from fasthtml.common import H1, A, Button, Details, Div, Form, Input, Label, P, Span, Strong, Summary, Table, Tbody, Td, Th, Thead, Tr, Template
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


def _source_card(source: object, *, preview_url: str = "") -> object:
    raw_name = str(getattr(source, "source_document", "") or "")
    pages = list(getattr(source, "page_range", None) or [])
    page_suffix = f" · {t('flow.diffs_page')} {pages[0]}" if pages else ""
    suggested = bool(getattr(source, "suggested", False))
    return Div(
        Div(
            A(f"{source_filename(raw_name)}{page_suffix}",
              href=preview_url or f"/batch/flow/file/{source.source_file_id}/preview?page={pages[0] if pages else 1}",
              hx_get=preview_url or f"/batch/flow/file/{source.source_file_id}/preview?page={pages[0] if pages else 1}",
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
        href=f"/batch/flow/file/{file_id}/preview?page={pages[0] if pages else 1}",
        hx_get=f"/batch/flow/file/{file_id}/preview?page={pages[0] if pages else 1}",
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
        "hx_disabled_elt": "#flow-diffs-footer button",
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


def _manual_value_form(
    job_id: str,
    field_item: object,
    *,
    compact: bool = False,
    expanded: bool = False,
) -> object:
    """Submit an explicit correction through the existing audited pick route."""
    return Div(Details(
        Summary(t("flow.diffs_edit_value") if compact else t("flow.diffs_manual_action")),
        Form(
            Input(type="hidden", name="field_key", value=getattr(field_item, "field_key", "")),
            Label(t("flow.diffs_manual_value"), Input(name="value", required=True,
                  value=getattr(field_item, "selected_value", ""), cls="flow-text")),
            Button(t("flow.diffs_save_short"), type="submit", cls="flow-btn flow-btn-secondary"),
            hx_post=f"/batch/flow/{job_id}/diffs/pick",
            hx_disabled_elt="#flow-diffs-footer button",
            cls="flow-manual-form",
            **flow_diffs_body_swap_attrs(),
        ),
        P(t("flow.diffs_unresolved_note"), cls="flow-muted"),
        cls="flow-manual-value",
        open=expanded,
    ), _decision_status(field_item))


def _decision_status(field_item: object, *, oob: bool = False) -> object:
    key = str(getattr(field_item, "field_key", ""))
    value = str(getattr(field_item, "selected_value", ""))
    return Div(
        Span(_fill_flow_template("flow.diffs_decision_saved", value=value), cls="visually-hidden") if value else None,
        id="flow-decision-" + hashlib.sha256(key.encode()).hexdigest()[:16],
        role="status", **({"hx_swap_oob": "innerHTML"} if oob else {}),
    )


def _conflict_card(job_id: str, field_item: object) -> object:
    label = _field_label(field_item)
    sources = list(getattr(field_item, "sources", ()) or ())
    options = list(getattr(field_item, "options", ()) or ())
    singleton = len(options) <= 1
    role_review = getattr(field_item, "review_reason", "") == "party_role_confirmation"
    source_review = getattr(field_item, "action", "") == "confirm_source"
    reason = str(getattr(field_item, "review_reason", ""))
    note_key = {
        "party_role_confirmation": "flow.diffs_party_role_note",
        "weight_source_gap": "flow.diffs_weight_source_gap",
        "weight_mismatch": "flow.diffs_weight_integrity",
        "weight_scope_mismatch": "flow.diffs_weight_scope",
        "package_total_mismatch": "flow.diffs_weight_sum",
        "invoice_arithmetic": "flow.diffs_arithmetic_note",
    }.get(reason, "flow.repair_confirm_source" if source_review else "flow.diffs_confirm_note" if singleton else "flow.diffs_review_note")
    note = (
        P(
            t(note_key),
            cls="flow-pad",
            style="padding-top:0;margin:0 0 8px",
        )
        if singleton or role_review or source_review
        else None
    )
    return Div(
        Div(
            Strong(
                label
                if reason == "invoice_arithmetic"
                else _fill_flow_template("flow.diffs_confirm_title", field=label)
                if singleton or role_review or source_review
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
        Div(*(_source_card(source) for source in sources if not options or not getattr(source, "option_id", "")), cls="flow-compare"),
        _manual_value_form(
            job_id,
            field_item,
            expanded=reason == "invoice_arithmetic",
        ),
        cls="flow-card",
        data_field_key=getattr(field_item, "field_key", ""),
        style="overflow:hidden",
    )


def _matched_source_label(field_item: object) -> str:
    sources = list(getattr(field_item, "sources", ()) or ())
    if not sources:
        return ""
    documents = []
    seen: set[str] = set()
    for source in sources:
        raw_name = str(getattr(source, "source_document", "") or "").strip()
        pages = list(getattr(source, "page_range", ()) or ())
        if not pages:
            match = re.search(r"#pages=(\d+)", raw_name)
            pages = [int(match[1])] if match else []
        document = source_filename(raw_name)
        if pages:
            document += f" ({t('flow.diffs_page')} {', '.join(map(str, pages))})"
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
            Span(value, cls="flow-matched-value" + (" flow-mono" if re.fullmatch(r"[A-Z0-9.,%/ -]+", value) else "")),
            Span(source_label, cls="flow-matched-source") if source_label else None,
            cls="flow-matched-meta",
        ),
        flow_badge(t("flow.diffs_match_badge"), "ok"),
        cls="flow-matched",
    )


def _amount_review_message(matrix: object) -> str:
    from customs_assistant.core.money import parse_money_amount

    fields = list(getattr(matrix, "fields", ()))
    if not any(getattr(f, "review_reason", "") == "invoice_arithmetic" and getattr(f, "requires_question", False) for f in fields):
        return ""
    def amount(field):
        sources = getattr(field, "sources", ())
        value = getattr(field, "selected_value", "") or getattr(field, "agreed_value", "") or (getattr(sources[0], "value_text", "") if sources else "")
        return parse_money_amount(str(value))
    invoice = next((amount(f) for f in fields if f.field_key == "invoice.total_amount"), None)
    lines = [amount(f) for f in fields if f.field_key.startswith("goods-line:") and f.field_key.endswith(":line_value")]
    if invoice and lines and all(v is not None for v in lines):
        total = sum(v.amount for v in lines)
        if total != invoice.amount:
            return _fill_flow_template("flow.diffs_amount_mismatch", invoice=f"{invoice.amount:,.2f} {invoice.currency or ''}", lines=f"{total:,.2f} {invoice.currency or ''}")
    return t("flow.diffs_arithmetic_note")


def _amount_notice(field: object, message: str, *, oob: bool = False) -> object:
    key = str(getattr(field, "field_key", ""))
    affected = (getattr(field, "review_reason", "") == "invoice_arithmetic"
                and getattr(field, "requires_question", False))
    return Div(message if affected else "", id="flow-amount-notice-" + hashlib.sha256(key.encode()).hexdigest()[:16],
               cls="flow-amount-warning", role="status", **({"hx_swap_oob": "outerHTML"} if oob else {}))


def _single_source_row(job_id: str, field: object, *, oob: bool = False, review_message: str = "") -> object:
    """Keep the editor in the value cell and audited actions in the action cell."""
    key = str(getattr(field, "field_key", ""))
    row_id = "flow-review-row-" + hashlib.sha256(key.encode()).hexdigest()[:16]
    form_id = row_id + "-form"
    sources = list(getattr(field, "sources", ()) or ())
    value = getattr(field, "selected_value", "") or getattr(field, "agreed_value", "")
    value = value or (getattr(sources[0], "value_text", "") if sources else "")
    excerpts = list(dict.fromkeys(str(getattr(s, "excerpt", "") or "").strip() for s in sources))
    return Tr(
            Td(_field_label(field)),
            Td(Span(humanize_fact_value(value) or "—", cls="flow-inline-read"),
               Div(Input(name="value", value=humanize_fact_value(value), form=form_id,
                         required=True, cls="flow-text", aria_label=_field_label(field)),
                   Span("ⓘ", title=t("flow.diffs_unresolved_note")), cls="flow-inline-editor"),
               Span(t("flow.diffs_saved_short"), cls="flow-inline-saved", role="status")
               if getattr(field, "selected_value", "") else None, _amount_notice(field, review_message), cls="flow-review-value"),
            Td(Div(*(_source_chip(s) for s in sources),
               Details(Summary("ⓘ", aria_label=t("flow.diffs_view_quote"), title=t("flow.diffs_view_quote")),
                       *(P(excerpt, cls="flow-choice-quote") for excerpt in excerpts if excerpt),
                       cls="flow-evidence-quote") if any(excerpts) else None,
               cls="flow-review-sources")),
            Td(Form(Input(type="hidden", name="field_key", value=key),
                    Button(t("flow.diffs_edit_value"), type="button", cls="flow-inline-read flow-inline-action",
                           onclick="var r=this.closest('tr');r.classList.add('is-editing');r.querySelector('input[name=value]').focus()"),
                    Div(Button(t("flow.diffs_save_short"), type="submit", cls="flow-inline-action"),
                        Button(t("flow.diffs_cancel"), type="button", cls="flow-inline-action",
                               onclick="this.form.reset();this.closest('tr').classList.remove('is-editing')"),
                        cls="flow-inline-editor"),
                    id=form_id, hx_post=f"/batch/flow/{job_id}/diffs/pick",
                    hx_disabled_elt="#flow-diffs-footer button",
                    **flow_diffs_body_swap_attrs()),
               _decision_status(field)),
            id=row_id, data_field_key=key,
            **({"hx_swap_oob": "outerHTML"} if oob else {}),
    )


def _single_source_table(job_id: str, fields: list[object], review_message: str = "") -> object:
    """Show non-conflicting facts compactly, with evidence and edits on demand."""
    return Div(Table(
        Thead(Tr(*(Th(t(key)) for key in (
            "flow.diffs_column_field", "flow.diffs_column_value", "flow.diffs_column_source", "flow.diffs_column_action",
        )))),
        Tbody(*(_single_source_row(job_id, field, review_message=review_message) for field in fields)), cls="flow-data flow-single-source-table",
    ), cls="flow-review-table-wrap")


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
                hx_disabled_elt="#flow-diffs-footer button",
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

    if hasattr(matrix, "question_fields"):
        return list(matrix.question_fields)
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

    if hasattr(matrix, "question_fields"):
        decisions = [f for f in matrix.fields if f.requires_question or (len(f.options) > 1 and f.status == "mismatch")]
        return sum(not f.requires_question for f in decisions), len(decisions)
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
    expected_revision: int = 0,
    resolved: int = 0,
    total: int = 0,
    review_message: str = "",
) -> object:
    """Compact Diffs action footer with the To-draft control."""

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
                "hx_vals": json.dumps({"mode": "resolve", "expected_revision": expected_revision}),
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
            cls="visually-hidden",
            role="status",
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


def _questions_panel(job_id: str, matrix: object, *, oob: bool = False) -> object:
    """Keep answered choices visible and expose any new dependent question."""
    fields = [field for field in getattr(matrix, "fields", ()) if
              getattr(field, "requires_question", False) or
              (getattr(field, "status", "") == "mismatch" and
               (not hasattr(matrix, "question_fields") or
                (getattr(field, "comparison_basis", "") == "different" and len(getattr(field, "options", ())) > 1)))]
    return Div(*(_conflict_card(job_id, field) for field in fields),
               id="flow-diffs-questions", cls="flow-stack",
               **({"hx_swap_oob": "outerHTML"} if oob else {}))


def origin_pick_status_partial(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    expected_revision: int = 0,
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
            expected_revision=expected_revision,
            resolved=resolved,
            total=total,
            review_message=_amount_review_message(matrix),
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


def _diffs_summary(matrix: object, unknown_documents: tuple[UnknownDocumentCard, ...] = (), *, oob: bool = False, additional_reviews: int = 0) -> object:
    """Render counts from the same current decisions as the footer."""
    pending = [f for f in getattr(matrix, "fields", ()) if not getattr(f, "selected_value", "")]
    mismatches = list(matrix.question_fields) if hasattr(matrix, "question_fields") else [f for f in pending if f.status == "mismatch"]
    missing = [] if hasattr(matrix, "question_fields") else [f for f in pending if _is_displayed_missing(f)]
    matched = [f for f in pending if f.comparison_basis == "corroborated"] if hasattr(matrix, "question_fields") else [f for f in pending if f.status == "match"]
    reviews = [f for f in mismatches if getattr(f, "action", "") == "confirm_source"] if hasattr(matrix, "question_fields") else [f for f in mismatches if getattr(f, "review_reason", "")]
    difference_count = len(mismatches) - len(reviews) + additional_reviews

    summary_badges = Div(
        flow_badge(
            _fill_flow_template("flow.diffs_count_diffs", count=difference_count),
            "warn",
        ),
        flow_badge(_fill_flow_template("flow.diffs_count_review", count=len(reviews)), "warn") if reviews else None,
        flow_badge(
            _fill_flow_template("flow.diffs_count_missing", count=len(missing)),
            "err",
        ) if missing else None,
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

    return Div(
        H1(
            _fill_flow_template("flow.disputes_title", count=len(mismatches) + additional_reviews) if hasattr(matrix, "question_fields") else
            _fill_flow_template("flow.diffs_review_title", count=len(mismatches) + additional_reviews) if reviews or additional_reviews else
            _fill_flow_template(
                "flow.diffs_title",
                diffs=difference_count,
                missing=len(missing),
            )
        ),
        P(t("flow.diffs_lead"), cls="flow-lead"),
        summary_badges,
        id="flow-diffs-summary",
        **({"hx_swap_oob": "outerHTML"} if oob else {}),
    )


def render_flow_diffs_body(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    error_message: str = "",
    *,
    job: object | None = None,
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
    missing = [f for f in pending if _is_displayed_missing(f)]
    matched = [f for f in pending if getattr(f, "status", "") == "match"]
    unchecked = [f for f in pending if getattr(f, "status", "") == "not_checked" and getattr(f, "sources", ())]
    if hasattr(matrix, "question_fields"):
        missing = []
        unknown_documents = ()
        matched = [f for f in pending if f.comparison_basis == "corroborated"]
        unchecked = [f for f in fields if f.comparison_basis == "single_source"]
        corrected = [f for f in corrected if f not in unchecked and f.status != "mismatch"]
    matched_section = (
        Details(
            Summary(t("flow.diffs_matched_title"), cls="flow-label"),
            *(_matched_row(field_item) for field_item in matched),
            cls="flow-card flow-pad flow-details",
        )
        if matched
        else None
    )

    from app.pages.batch_flow.packet_issues import render_packet_repairs, dispute_issues
    stage = Div(
        _diffs_summary(matrix, unknown_documents, additional_reviews=len(dispute_issues(job)) if job is not None else 0),
        render_packet_repairs(job) if job is not None else None,
        Div(t("flow.semantic_check_unavailable"), cls="alert alert-warning", role="status")
        if any(outcome.status == "not_checked" and outcome.reason in {"failed", "invalidated"}
               for outcome in getattr(matrix, "check_outcomes", {}).values()) else None,
        Div(
            *(
                _unknown_document_card(job_id, card)
                for card in unknown_documents
            ),
            _questions_panel(job_id, matrix),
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
                _single_source_table(job_id, unchecked, _amount_review_message(matrix)),
                id="flow-amount-fields",
                cls="flow-card flow-pad",
            ) if unchecked else None,
            cls="flow-stack",
        ),
        Div(P(error_message), cls="flow-banner flow-banner-err") if error_message else None,
        cls="flow-stage",
    )
    return Div(stage, Div(id="flow-modal"), id="flow-diffs-body", **flow_root_guard_attrs())


def render_flow_diffs_footer(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    expected_revision: int = 0,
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
        Div(id="flow-diffs-error"),
        _diffs_footer_bar(
            job_id,
            unresolved,
            expected_revision=expected_revision,
            resolved=resolved,
            total=total,
            review_message=_amount_review_message(matrix),
        ),
        **attrs,
    )


def render_flow_diffs_pick_html(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    job: object | None = None,
    expected_revision: int = 0,
    origin_explicitly_unknown: bool = False,
    error_message: str = "",
    updated_field_key: str | None = None,
) -> str:
    """Refresh saved values, dependent questions and the authoritative footer.

    Keep the page shell and unrelated in-progress editors in place. A rejected
    correction changes only the error and footer, preserving the typed input.
    """

    error = Div(
        Div(P(error_message), cls="flow-banner flow-banner-err")
        if error_message
        else None,
        id="flow-diffs-error",
        hx_swap_oob="innerHTML",
    )
    from app.pages.batch_flow.packet_issues import render_packet_repairs, dispute_issues
    return to_xml(
        render_flow_diffs_footer(
            job_id,
            matrix,
            unknown_documents,
            origin_explicitly_unknown=origin_explicitly_unknown,
            expected_revision=expected_revision,
            oob=True,
        )
    ) + to_xml(error) + ("" if error_message else (
        (to_xml(render_packet_repairs(job, oob=True)) if job is not None else "") + to_xml(_diffs_summary(matrix, unknown_documents, oob=True, additional_reviews=len(dispute_issues(job)) if job is not None else 0)) +
        to_xml(_questions_panel(job_id, matrix, oob=True)) + "".join(
            to_xml(_amount_notice(field, _amount_review_message(matrix), oob=True))
            for field in getattr(matrix, "fields", ())
            if getattr(field, "comparison_basis", "") == "single_source" and field.field_key != updated_field_key
        ) + "".join(
            to_xml(Template(_single_source_row(job_id, field, oob=True, review_message=_amount_review_message(matrix))))
            for field in getattr(matrix, "fields", ())
            if getattr(field, "selected_value", "")
            and (updated_field_key is None or field.field_key == updated_field_key)
            and (getattr(field, "comparison_basis", "") == "single_source"
                 or getattr(field, "status", "") == "not_checked")
        )
    ))



def render_flow_diffs_page(
    job_id: str,
    matrix: object,
    unknown_documents: tuple[UnknownDocumentCard, ...] = (),
    *,
    job: object | None = None,
    expected_revision: int = 0,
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
            job=job,
        ),
        render_flow_diffs_footer(
            job_id,
            matrix,
            unknown_documents,
            origin_explicitly_unknown=origin_explicitly_unknown,
            expected_revision=expected_revision,
        ),
        flow_busy_overlay(),
        id="flow-root",
        **flow_root_guard_attrs(),
    )
