"""Screen 4 — draft declaration with TARIC/origin/valuation side sheets."""

from __future__ import annotations

from fasthtml.common import (
    H1,
    H2,
    A,
    Button,
    Details,
    Div,
    Form,
    Input,
    P,
    Span,
    Summary,
    Table,
    Tbody,
    Td,
    Th,
    Thead,
    Tr,
)

from app.i18n import t
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_banner,
    flow_busy_overlay,
    flow_footer,
    flow_meta_bar,
    flow_packet_label,
    flow_stepper,
    flow_styles,
    source_card,
    taric_code_html,
)
from customs_assistant.batch.duty_treatment import EU_ORIGIN_NO_IMPORT_DUTY


def _matrix_value(matrix: object, field_key: str) -> str:
    for field_item in getattr(matrix, "fields", ()) or ():
        if getattr(field_item, "field_key", "") != field_key:
            continue
        return str(
            getattr(field_item, "selected_value", "")
            or getattr(field_item, "agreed_value", "")
            or (
                getattr(field_item, "sources")[0].value_text
                if getattr(field_item, "sources", None)
                else ""
            )
        )
    return ""


def _reviewed_value(reviewed_values: dict[str, str], field_key: str) -> str:
    return str(reviewed_values.get(field_key) or "")


def _usable_origin(raw: object) -> str:
    text = str(raw or "").strip()
    if not text or text in {"—", "=", "-"} or text.casefold() in {"n/a", "na"}:
        return ""
    return text


def _display_value(
    matrix: object,
    reviewed_values: dict[str, str],
    field_key: str,
) -> str:
    return _reviewed_value(reviewed_values, field_key) or _matrix_value(matrix, field_key)


def _money(value: object) -> str:
    try:
        return f"{float(value):,.2f}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def _draft_input(
    job_id: str,
    field_key: str,
    value: str,
    *,
    extra_cls: str = "",
    placeholder: str = "",
) -> object:
    """Plain text input that persists on blur without swapping the draft body."""

    return Input(
        cls=f"flow-text {extra_cls}".strip(),
        name="value",
        value=value or "",
        placeholder=placeholder,
        hx_post=f"/batch/flow/{job_id}/draft/field",
        hx_trigger="change, blur",
        hx_vals=f'{{"field_key": "{field_key}"}}',
        hx_target="#flow-draft-save-status",
        hx_swap="innerHTML",
        hx_include="this",
    )


def _goods_input(
    job_id: str,
    line_number: int,
    field: str,
    value: str,
    *,
    extra_cls: str = "",
) -> object:
    return Input(
        cls=f"flow-text {extra_cls}".strip(),
        name="value",
        value=value or "",
        hx_post=f"/batch/flow/{job_id}/line/{line_number}/goods",
        hx_trigger="change, blur",
        hx_vals=f'{{"field": "{field}"}}',
        hx_target="#flow-draft-save-status",
        hx_swap="innerHTML",
        hx_include="this",
    )


def _kv_input(
    job_id: str,
    label: str,
    field_key: str,
    value: str,
    extra: object = None,
    *,
    extra_cls: str = "",
) -> tuple[object, object]:
    return (
        Div(label, cls="k"),
        Div(
            _draft_input(job_id, field_key, value, extra_cls=extra_cls),
            extra,
            style="display:flex;align-items:center;gap:6px",
        ),
    )


def render_flow_draft_pending(
    job_id: str,
    error_message: str = "",
    *,
    blocked: bool = False,
) -> object:
    """Render the polling placeholder, or a parked error with no spinner."""

    if blocked:
        return Div(
            Div(
                flow_banner(error_message or t("flow.draft_blocked"), "err"),
                cls="flow-stage is-wide",
                style="padding-top:0",
            ),
            flow_footer(
                Span(t("flow.draft_blocked_hint"), cls="flow-hint"),
                Div(cls="flow-spacer"),
                A(
                    t("flow.draft_back_diffs"),
                    href=f"/batch/flow/{job_id}/diffs",
                    cls="flow-btn flow-btn-primary",
                    style="text-decoration:none",
                ),
            ),
            id="flow-draft-body",
        )
    banner = flow_banner(error_message, "err") if error_message else None
    return Div(
        Div(
            Div(
                Span(cls="flow-spinner flow-spinner-xl", aria_hidden="true"),
                Div(t("flow.draft_pending"), cls="flow-busy-title"),
                banner,
                cls="flow-busy-inner",
            ),
            cls="flow-stage is-wide flow-pending",
            style="padding-top:0",
        ),
        id="flow-draft-body",
        hx_get=f"/batch/flow/{job_id}/draft/body",
        hx_trigger="every 1.5s",
        hx_target="#flow-draft-body",
        hx_swap="outerHTML",
    )


def _duty_percent_display(item: object) -> str:
    duty_rate = getattr(item, "duty_rate", None)
    if duty_rate is None or float(duty_rate) < 0:
        return ""
    return f"{float(duty_rate):g}"


def _duty_cell(job_id: str, item: object) -> object:
    line_number = int(getattr(item, "line_number", 0) or 0)
    proof = str(getattr(item, "proof_of_origin", "") or "")
    hint = None
    duty_rate = getattr(item, "duty_rate", None)
    basis = str(getattr(item, "duty_treatment_basis", "") or "")
    if basis == EU_ORIGIN_NO_IMPORT_DUTY:
        hint = flow_badge(t("flow.draft_duty_eu_exempt"), "ok")
    elif duty_rate is not None and float(duty_rate) == 0 and "atr" in proof.lower():
        hint = Span(t("flow.draft_duty_atr_hint"), cls="flow-muted")
    return Div(
        Input(
            cls="flow-text flow-mono",
            name="value",
            value=_duty_percent_display(item),
            placeholder=t("flow.draft_duty_unknown"),
            inputmode="decimal",
            hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
            hx_trigger="change, blur",
            hx_vals='{"kind": "duty"}',
            hx_target="#flow-draft-save-status",
            hx_swap="innerHTML",
            hx_include="this",
        ),
        Span("%", cls="flow-duty-suffix"),
        hint,
        cls="flow-duty-edit",
    )


def _line_row(
    job_id: str,
    item: object,
    *,
    matrix: object,
    reviewed_values: dict[str, str],
    flagged: bool,
    diffs_seen: bool,
) -> object:
    line_number = int(getattr(item, "line_number", 0) or 0)
    quantity = getattr(item, "quantity", None)
    unit = getattr(item, "unit", "") or ""
    quantity_text = f"{quantity:g} {unit}".strip() if quantity is not None else ""
    origin = (
        _usable_origin(_display_value(matrix, reviewed_values, "country.origin_country"))
        or _usable_origin(getattr(item, "origin_country", ""))
        or "—"
    )
    customs_value = getattr(item, "customs_value", None)
    currency = str(getattr(item, "currency", "") or "EUR")
    packages = _display_value(matrix, reviewed_values, "package.package_count")
    net = _display_value(matrix, reviewed_values, "package.net_weight")
    gross = _display_value(matrix, reviewed_values, "package.gross_weight")
    sheet_attrs = {
        "hx_target": "#flow-sheet",
        "hx_swap": "outerHTML",
    }
    pkg_chip = None
    gross_chip = None
    if diffs_seen:
        pkg_chip = flow_badge(
            t("flow.draft_chip_unconfirmed_packages") if flagged else t("flow.draft_chip_from_invoice"),
            "warn" if flagged else "ok",
        )
        gross_chip = flow_badge(
            t("flow.draft_chip_unconfirmed_gross") if flagged else t("flow.draft_chip_from_packing"),
            "warn" if flagged else "ok",
        )
    return Tr(
        Td(_goods_input(job_id, line_number, "line_number", str(line_number), extra_cls="flow-line-no")),
        Td(
            _goods_input(
                job_id,
                line_number,
                "description",
                str(getattr(item, "description", "") or ""),
            )
        ),
        Td(
            Div(
                Div(
                    Span(t("flow.draft_packages"), cls="flow-label"),
                    _draft_input(
                        job_id,
                        "package.package_count",
                        packages,
                        placeholder=t("flow.draft_packages"),
                    ),
                    cls="flow-qty-field",
                ),
                Div(
                    Span(t("flow.draft_net"), cls="flow-label"),
                    _draft_input(
                        job_id,
                        "package.net_weight",
                        net or quantity_text,
                        placeholder=t("flow.draft_net"),
                    ),
                    cls="flow-qty-field",
                ),
                Div(
                    Span(t("flow.draft_gross"), cls="flow-label"),
                    _draft_input(
                        job_id,
                        "package.gross_weight",
                        gross,
                        placeholder=t("flow.draft_gross"),
                    ),
                    cls="flow-qty-field",
                ),
                pkg_chip,
                gross_chip,
                cls="flow-cell-edit",
            )
        ),
        Td(
            taric_code_html(getattr(item, "taric_code", None)),
            cls="flow-click",
            hx_get=f"/batch/flow/{job_id}/sheet/taric/{line_number}",
            **sheet_attrs,
        ),
        Td(
            origin,
            cls="flow-click",
            hx_get=f"/batch/flow/{job_id}/sheet/origin/{line_number}",
            **sheet_attrs,
        ),
        Td(
            f"{currency} {_money(customs_value)}",
            cls="flow-click",
            hx_get=f"/batch/flow/{job_id}/sheet/value/{line_number}",
            **sheet_attrs,
        ),
        Td(_duty_cell(job_id, item)),
    )


def render_flow_draft_body(
    job_id: str,
    *,
    items: list[object],
    matrix: object,
    worksheet: object | None,
    flagged: bool,
    lodging_office: str,
    reviewed_values: dict[str, str] | None = None,
    diffs_seen: bool = False,
) -> object:
    """Render the draft body: summary cards, line table, footer.

    Args:
        job_id: Batch job identifier.
        items: Processed line items from the decision pipeline.
        matrix: Comparison matrix with reviewer-resolved values.
        worksheet: ``DeclarationValuationWorksheet`` or None.
        flagged: Whether the reviewer proceeded with flagged differences.
        lodging_office: Currently configured lodging customs office.
        reviewed_values: Overlay of ``CORRECT_FACT`` values.
        diffs_seen: Whether the diffs screen ran for this job.

    Returns:
        FastHTML div with id ``flow-draft-body``.
    """

    values = reviewed_values or {}
    banners: list[object] = []
    if flagged:
        banners.append(flow_banner(t("flow.draft_banner_flagged"), "warn"))
    elif diffs_seen:
        banners.append(flow_banner(t("flow.draft_banner_resolved"), "ok"))
    else:
        banners.append(flow_banner(t("flow.draft_banner_info"), "info"))
    if not (lodging_office or "").strip():
        banners.append(flow_banner(t("flow.draft_banner_lodging"), "warn"))

    shipment = getattr(worksheet, "shipment", None)
    freight = getattr(shipment, "freight_to_eu_border", None) if shipment else None
    insurance = getattr(shipment, "insurance_cost", None) if shipment else None
    invoice_total = _display_value(matrix, values, "invoice.total_amount")
    currency = _display_value(matrix, values, "currency.transaction_currency") or "EUR"
    freight_text = _display_value(matrix, values, "valuation.freight_amount")
    if not freight_text and freight is not None:
        freight_text = f"{currency} {_money(freight)}"
    insurance_text = _display_value(matrix, values, "valuation.insurance_amount")
    insurance_missing = not insurance_text and insurance is None
    if not insurance_text and insurance is not None:
        insurance_text = f"{currency} {_money(insurance)}"

    seller_chip = None
    if diffs_seen:
        seller_chip = flow_badge(
            t("flow.draft_chip_unconfirmed_name") if flagged else t("flow.draft_chip_from_atr"),
            "warn" if flagged else "ok",
        )

    procedure = _reviewed_value(values, "flow.procedure") or t("flow.nav_procedure")
    invoice_ref = _reviewed_value(values, "flow.invoice_ref")
    declarant = _reviewed_value(values, "flow.declarant")

    cards = Div(
        Div(
            Div(t("flow.draft_card_shipment"), cls="flow-label"),
            Div(
                *_kv_input(job_id, t("flow.draft_procedure"), "flow.procedure", procedure),
                *_kv_input(job_id, t("flow.draft_invoice_ref"), "flow.invoice_ref", invoice_ref),
                *_kv_input(
                    job_id,
                    t("flow.draft_incoterm"),
                    "incoterm.code",
                    _display_value(matrix, values, "incoterm.code"),
                ),
                *_kv_input(
                    job_id,
                    t("flow.draft_transport"),
                    "transport.vessel_or_vehicle",
                    _display_value(matrix, values, "transport.vessel_or_vehicle")
                    or _display_value(matrix, values, "transport.mode"),
                ),
                cls="flow-kv",
                style="margin-top:8px",
            ),
            cls="flow-card flow-pad",
        ),
        Div(
            Div(t("flow.draft_card_parties"), cls="flow-label"),
            Div(
                *_kv_input(
                    job_id,
                    t("flow.draft_exporter"),
                    "party.seller",
                    _display_value(matrix, values, "party.seller"),
                    seller_chip,
                ),
                *_kv_input(
                    job_id,
                    t("flow.draft_importer"),
                    "party.buyer",
                    _display_value(matrix, values, "party.buyer"),
                ),
                *_kv_input(job_id, t("flow.draft_declarant"), "flow.declarant", declarant),
                cls="flow-kv",
                style="margin-top:8px",
            ),
            cls="flow-card flow-pad",
        ),
        Div(
            Div(t("flow.draft_card_values"), cls="flow-label"),
            Div(
                *_kv_input(
                    job_id,
                    t("flow.draft_invoice_value"),
                    "invoice.total_amount",
                    invoice_total,
                ),
                *_kv_input(
                    job_id,
                    t("flow.draft_freight"),
                    "valuation.freight_amount",
                    freight_text,
                ),
                *_kv_input(
                    job_id,
                    t("flow.draft_insurance"),
                    "valuation.insurance_amount",
                    insurance_text,
                    flow_badge(t("flow.draft_insurance_missing"), "warn")
                    if insurance_missing
                    else None,
                ),
                *_kv_input(
                    job_id,
                    t("flow.draft_office"),
                    "lodging_office",
                    lodging_office,
                    extra_cls="" if (lodging_office or "").strip() else "is-blocking",
                ),
                cls="flow-kv",
                style="margin-top:8px",
            ),
            cls="flow-card flow-pad",
        ),
        cls="flow-grid-3",
        style="margin-bottom:16px",
    )

    table = Div(
        Table(
            Thead(
                Tr(
                    Th(t("flow.draft_col_line")),
                    Th(t("flow.draft_col_description")),
                    Th(t("flow.draft_col_quantity")),
                    Th("TARIC"),
                    Th(t("flow.draft_col_origin")),
                    Th(t("flow.draft_col_value")),
                    Th(t("flow.draft_col_duty")),
                )
            ),
            Tbody(
                *(
                    _line_row(
                        job_id,
                        item,
                        matrix=matrix,
                        reviewed_values=values,
                        flagged=flagged,
                        diffs_seen=diffs_seen,
                    )
                    for item in items
                )
            ),
            cls="flow-data",
        ),
        cls="flow-card",
        style="overflow:auto",
    )

    back_href = f"/batch/flow/{job_id}/diffs" if diffs_seen else "/batch/flow/scan"
    back_label = t("flow.draft_back_diffs") if diffs_seen else t("flow.draft_back_scan")
    footer = flow_footer(
        Span(t("flow.draft_footer_hint"), cls="flow-hint"),
        Span(id="flow-draft-save-status", cls="flow-hint"),
        Div(cls="flow-spacer"),
        A(
            back_label,
            href=back_href,
            cls="flow-btn flow-btn-secondary",
            style="text-decoration:none",
        ),
        Button(
            t("flow.draft_export_xml"),
            cls="flow-btn flow-btn-primary",
            hx_get=f"/batch/flow/{job_id}/export/modal",
            hx_target="#flow-modal",
            hx_swap="innerHTML",
        ),
    )

    return Div(
        Div(
            H1(t("flow.draft_title")),
            P(t("flow.draft_lead"), cls="flow-lead"),
            *banners,
            cards,
            table,
            P(t("flow.draft_atr_note"), cls="flow-muted", style="margin-top:12px"),
            cls="flow-stage is-wide",
            style="padding-top:0",
        ),
        footer,
        id="flow-draft-body",
    )


def render_flow_draft_page(
    job_id: str,
    body: object,
    *,
    skip_diffs: bool = False,
) -> object:
    """Render the full draft screen shell (screen 4)."""

    return Div(
        flow_styles(),
        flow_meta_bar(packet_label=flow_packet_label(job_id=job_id)),
        flow_stepper("draft", skip_diffs=skip_diffs),
        body,
        Div(id="flow-sheet", cls="flow-sheet"),
        Div(id="flow-modal"),
        flow_busy_overlay(),
        id="flow-root",
    )


def render_draft_save_status() -> object:
    """Tiny HTMX fragment confirming an inline save without re-rendering."""

    return Span(t("flow.draft_save_ok"), cls="flow-hint")


def _short_snippet(text: str, limit: int = 160) -> str:
    raw = " ".join(str(text or "").split())
    if not raw:
        return ""
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def _sheet_accordion(title: str, *children: object) -> object:
    return Details(
        Summary(title),
        Div(*children, style="padding-top:8px"),
        cls="flow-sheet-acc",
    )


def _workbench_validator_notes(workbench: object | None) -> list[str]:
    if workbench is None:
        return []
    notes: list[str] = []
    for action in list(getattr(workbench, "review_actions", ()) or ()):
        text = str(
            getattr(action, "reason", "")
            or getattr(action, "label", "")
            or getattr(action, "message", "")
            or getattr(action, "action_id", "")
        ).strip()
        if text:
            notes.append(text)
    return notes


def _sheet_shell(
    *,
    badge: str,
    title: str,
    stats: object,
    snippet: str,
    body: list[object],
    form_id: str,
) -> object:
    """Render the 420px side-sheet: badge, stats, snippet, accordions, one Save."""

    return Div(
        Div(
            Div(
                Div(badge, cls="flow-label"),
                Button(
                    "✕",
                    type="button",
                    cls="flow-btn flow-btn-ghost",
                    title=t("flow.scan_preview_close"),
                    hx_get="/batch/flow/sheet/close",
                    hx_target="#flow-sheet",
                    hx_swap="outerHTML",
                    style="margin-left:auto;padding:4px 8px",
                ),
                style="display:flex;align-items:center;gap:8px",
            ),
            H2(title, style="margin:4px 0 0"),
            cls="flow-sheet-h",
        ),
        Div(
            stats,
            P(snippet, cls="flow-muted", style="margin:8px 0 0") if snippet else None,
            *body,
            cls="flow-sheet-b",
        ),
        Div(
            Button(
                t("flow.sheet_close"),
                type="submit",
                form=form_id,
                cls="flow-btn flow-btn-primary",
            ),
            cls="flow-sheet-f",
        ),
        id="flow-sheet",
        cls="flow-sheet is-open",
    )


def render_closed_sheet() -> object:
    """Render the empty (closed) side sheet placeholder."""

    return Div(id="flow-sheet", cls="flow-sheet")


def render_taric_sheet(
    job_id: str,
    item: object,
    *,
    workbench: object | None = None,
) -> object:
    """Render the TARIC suggestion side sheet for one line.

    Args:
        job_id: Batch job identifier.
        item: ``ProcessedLineItem`` for the line.
        workbench: Optional classification workbench with candidates.

    Returns:
        FastHTML side-sheet element.
    """

    line_number = int(getattr(item, "line_number", 0) or 0)
    form_id = f"flow-sheet-form-taric-{line_number}"
    description = str(getattr(item, "taric_description", "") or "")
    reasoning = str(getattr(item, "classification_reasoning", "") or "")
    alternatives = list(getattr(item, "alternatives", ()) or ())
    validator_notes = _workbench_validator_notes(workbench)

    alt_blocks: list[object] = []
    for alternative in alternatives[:4]:
        alt_blocks.append(
            Div(
                Div(
                    taric_code_html(
                        getattr(alternative, "taric_code", None), size="is-muted"
                    ),
                    flow_badge(t("flow.sheet_taric_rejected"), "muted"),
                    cls="flow-candidate-row",
                ),
                Div(
                    str(
                        getattr(alternative, "reasoning", "")
                        or getattr(alternative, "description", "")
                        or ""
                    ),
                    cls="flow-candidate-reason",
                ),
                cls="flow-candidate",
            )
        )

    body: list[object] = []
    if reasoning:
        body.append(_sheet_accordion(t("flow.sheet_taric_why"), P(reasoning)))
    if alt_blocks:
        body.append(_sheet_accordion(t("flow.sheet_taric_alternatives"), *alt_blocks))
    if validator_notes:
        body.append(
            _sheet_accordion(
                t("flow.sheet_technical"),
                *(P(note, cls="flow-muted") for note in validator_notes),
            )
        )
    body.append(
        Form(
            Div(t("flow.sheet_taric_yours"), cls="flow-label", style="margin:16px 0 8px"),
            Input(
                cls="flow-text flow-mono",
                name="value",
                value=str(getattr(item, "taric_code", "") or ""),
            ),
            Input(type="hidden", name="kind", value="taric"),
            P(t("flow.sheet_taric_manual_note"), cls="flow-muted", style="margin-top:8px"),
            id=form_id,
            hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
            hx_target="#flow-draft-body",
            hx_swap="outerHTML",
        )
    )
    return _sheet_shell(
        badge=t("flow.sheet_taric_badge"),
        title=t("flow.sheet_taric_title"),
        stats=Div(
            taric_code_html(getattr(item, "taric_code", None), size="is-lg"),
            style="margin-bottom:8px",
        ),
        snippet=_short_snippet(description),
        body=body,
        form_id=form_id,
    )


def render_origin_sheet(job_id: str, item: object) -> object:
    """Render the origin dossier side sheet (origin vs A.TR vs dispatch)."""

    line_number = int(getattr(item, "line_number", 0) or 0)
    origin = str(getattr(item, "origin_country", "") or "—")
    form_id = f"flow-sheet-form-origin-{line_number}"
    reasoning = str(getattr(item, "origin_reasoning", "") or "")
    evidence = list(getattr(item, "origin_evidence", ()) or ())
    proof = getattr(item, "proof_of_origin", None)

    details: list[object] = []
    if reasoning:
        details.append(P(reasoning))
    for entry in evidence[:4]:
        details.append(source_card(t("flow.sheet_origin_evidence"), str(entry)))
    if proof:
        details.append(Div(t("flow.sheet_origin_proof"), cls="flow-label"))
        details.append(P(str(proof)))

    body: list[object] = [
        flow_banner(t("flow.sheet_origin_atr_warning"), "warn"),
    ]
    if details:
        body.append(_sheet_accordion(t("flow.sheet_origin_country"), *details))
    body.append(
        Form(
            Div(t("flow.sheet_origin_change"), cls="flow-label", style="margin:16px 0 8px"),
            Input(cls="flow-text", name="value", value=origin if origin != "—" else ""),
            Input(type="hidden", name="kind", value="origin"),
            id=form_id,
            hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
            hx_target="#flow-draft-body",
            hx_swap="outerHTML",
        )
    )
    return _sheet_shell(
        badge=t("flow.sheet_origin_badge"),
        title=t("flow.sheet_origin_title"),
        stats=Div(origin, style="font-size:20px;font-weight:700;color:#0F172A"),
        snippet=_short_snippet(reasoning),
        body=body,
        form_id=form_id,
    )


def render_value_sheet(
    job_id: str,
    item: object,
    *,
    worksheet: object | None = None,
) -> object:
    """Render the customs-value ledger side sheet (Art. 70 cascade)."""

    line_number = int(getattr(item, "line_number", 0) or 0)
    form_id = f"flow-sheet-form-value-{line_number}"
    currency = str(getattr(item, "currency", "") or "EUR")
    customs_value = getattr(item, "customs_value", None)
    invoice_value = getattr(item, "invoice_value", None)
    shipment = getattr(worksheet, "shipment", None)
    freight = getattr(shipment, "freight_to_eu_border", None) if shipment else None
    insurance = getattr(shipment, "insurance_cost", None) if shipment else None

    def ledger_row(label: str, value: object, *, op: str = "", total: bool = False) -> object:
        return Div(
            Span(label),
            Span(Span(op, cls="op") if op else None, _money(value)),
            cls=f"flow-ledger-row{' is-total' if total else ''}",
        )

    ledger = Div(
        ledger_row(t("flow.sheet_value_invoice"), invoice_value),
        ledger_row(t("flow.sheet_value_freight"), freight or 0, op="+"),
        ledger_row(t("flow.sheet_value_insurance"), insurance or 0, op="+"),
        ledger_row(t("flow.sheet_value_total"), customs_value, total=True),
        cls="flow-ledger",
    )
    extra: list[object] = []
    breakdown = getattr(item, "duty_breakdown", None)
    if breakdown:
        extra.append(P(str(breakdown), cls="flow-muted", style="font-size:12px"))

    body: list[object] = [
        _sheet_accordion(t("flow.sheet_value_note"), ledger, *extra),
        Form(
            Div(t("flow.sheet_value_manual"), cls="flow-label", style="margin:16px 0 8px"),
            Input(
                cls="flow-text flow-mono",
                name="value",
                value=f"{customs_value:.2f}" if customs_value is not None else "",
            ),
            Input(type="hidden", name="kind", value="value"),
            id=form_id,
            hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
            hx_target="#flow-draft-body",
            hx_swap="outerHTML",
        ),
    ]
    return _sheet_shell(
        badge=t("flow.sheet_value_badge"),
        title=t("flow.sheet_value_title"),
        stats=Div(
            f"{currency} {_money(customs_value)}",
            style="font-size:20px;font-weight:700;color:#0F172A",
        ),
        snippet=_short_snippet(t("flow.sheet_value_note")),
        body=body,
        form_id=form_id,
    )
