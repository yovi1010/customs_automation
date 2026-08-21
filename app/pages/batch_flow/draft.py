"""Screen 4 — draft declaration with TARIC/origin/valuation side sheets."""

from __future__ import annotations

from fasthtml.common import (
    H1,
    H2,
    A,
    Button,
    Div,
    Form,
    Input,
    P,
    Span,
    Strong,
    Table,
    Tbody,
    Td,
    Th,
    Thead,
    Tr,
)

from app.i18n import get_lang, t
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_banner,
    flow_footer,
    flow_stepper,
    flow_styles,
    source_card,
    taric_code_html,
)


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


def _money(value: object) -> str:
    try:
        return f"{float(value):,.2f}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def _kv(label: str, *value: object) -> tuple[object, object]:
    return Div(label, cls="k"), Div(*value)


def render_flow_draft_pending(job_id: str) -> object:
    """Render the polling placeholder while decisions are computed."""

    return Div(
        Div(
            flow_banner(t("flow.draft_pending"), "info"),
            cls="flow-stage",
            style="padding-top:0",
        ),
        id="flow-draft-body",
        hx_get=f"/batch/flow/{job_id}/draft/body",
        hx_trigger="every 1.5s",
        hx_target="#flow-draft-body",
        hx_swap="outerHTML",
    )


def _line_row(job_id: str, item: object) -> object:
    line_number = int(getattr(item, "line_number", 0) or 0)
    quantity = getattr(item, "quantity", None)
    unit = getattr(item, "unit", "") or ""
    quantity_text = f"{quantity:g} {unit}".strip() if quantity is not None else "—"
    origin = str(getattr(item, "origin_country", "") or "—")
    customs_value = getattr(item, "customs_value", None)
    currency = str(getattr(item, "currency", "") or "EUR")
    duty_rate = getattr(item, "duty_rate", None)
    duty_text = f"{duty_rate:g}%" if duty_rate is not None else t("flow.draft_duty_unknown")
    sheet_attrs = {
        "hx_target": "#flow-sheet",
        "hx_swap": "outerHTML",
    }
    return Tr(
        Td(str(line_number)),
        Td(str(getattr(item, "description", "") or "")),
        Td(quantity_text),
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
        Td(duty_text),
    )


def render_flow_draft_body(
    job_id: str,
    *,
    items: list[object],
    matrix: object,
    worksheet: object | None,
    flagged: bool,
    lodging_office: str,
) -> object:
    """Render the draft body: summary cards, line table, footer.

    Args:
        job_id: Batch job identifier.
        items: Processed line items from the decision pipeline.
        matrix: Comparison matrix with reviewer-resolved values.
        worksheet: ``DeclarationValuationWorksheet`` or None.
        flagged: Whether the reviewer proceeded with flagged differences.
        lodging_office: Currently configured lodging customs office.

    Returns:
        FastHTML div with id ``flow-draft-body``.
    """

    intro = (
        flow_banner(t("flow.draft_banner_flagged"), "warn")
        if flagged
        else flow_banner(t("flow.draft_banner_info"), "info")
    )
    shipment = getattr(worksheet, "shipment", None)
    freight = getattr(shipment, "freight_to_eu_border", None) if shipment else None
    insurance = getattr(shipment, "insurance_cost", None) if shipment else None
    invoice_total = _matrix_value(matrix, "invoice.total_amount")
    currency = _matrix_value(matrix, "currency.transaction_currency") or "EUR"

    cards = Div(
        Div(
            Div(t("flow.draft_card_shipment"), cls="flow-label"),
            Div(
                *_kv(t("flow.draft_incoterm"), _matrix_value(matrix, "incoterm.code") or "—"),
                *_kv(
                    t("flow.draft_transport"),
                    _matrix_value(matrix, "transport.vessel_or_vehicle")
                    or _matrix_value(matrix, "transport.mode")
                    or "—",
                ),
                *_kv(t("flow.draft_goods"), _matrix_value(matrix, "goods.description") or "—"),
                cls="flow-kv",
                style="margin-top:8px",
            ),
            cls="flow-card flow-pad",
        ),
        Div(
            Div(t("flow.draft_card_parties"), cls="flow-label"),
            Div(
                *_kv(t("flow.draft_exporter"), _matrix_value(matrix, "party.seller") or "—"),
                *_kv(t("flow.draft_importer"), _matrix_value(matrix, "party.buyer") or "—"),
                cls="flow-kv",
                style="margin-top:8px",
            ),
            cls="flow-card flow-pad",
        ),
        Div(
            Div(t("flow.draft_card_values"), cls="flow-label"),
            Div(
                *_kv(t("flow.draft_invoice_value"), invoice_total or "—"),
                *_kv(
                    t("flow.draft_freight"),
                    f"{currency} {_money(freight)}" if freight is not None else "—",
                ),
                *_kv(
                    t("flow.draft_insurance"),
                    f"{currency} {_money(insurance)}"
                    if insurance is not None
                    else Span(
                        "— ",
                        flow_badge(t("flow.draft_insurance_missing"), "warn"),
                    ),
                ),
                *_kv(t("flow.draft_office"), lodging_office or "—"),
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
            Tbody(*(_line_row(job_id, item) for item in items)),
            cls="flow-data",
        ),
        cls="flow-card",
        style="overflow:auto",
    )

    footer = flow_footer(
        Span(t("flow.draft_footer_hint"), cls="flow-hint"),
        Div(cls="flow-spacer"),
        A(
            t("flow.draft_full_declaration"),
            href=f"/batch/flow/{job_id}/declaration",
            cls="flow-btn flow-btn-secondary",
            style="text-decoration:none",
        ),
        A(
            t("flow.draft_excel"),
            href=f"/batch/export/{job_id}/excel",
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
            intro,
            cards,
            table,
            P(t("flow.draft_atr_note"), cls="flow-muted", style="margin-top:12px"),
            cls="flow-stage",
            style="padding-top:0",
        ),
        footer,
        id="flow-draft-body",
    )


def render_flow_draft_page(job_id: str, body: object) -> object:
    """Render the full draft screen shell (screen 4)."""

    return Div(
        flow_styles(),
        flow_stepper("draft"),
        body,
        Div(id="flow-sheet", cls="flow-sheet"),
        Div(id="flow-modal"),
        id="flow-root",
    )


def _sheet_shell(
    *,
    badge: str,
    title: str,
    body: list[object],
    actions: list[object],
) -> object:
    """Render the 420px side-sheet container."""

    return Div(
        Div(
            Div(badge, cls="flow-label"),
            H2(title, style="margin:4px 0 0"),
            cls="flow-sheet-h",
        ),
        Div(*body, cls="flow-sheet-b"),
        Div(*actions, cls="flow-sheet-f"),
        id="flow-sheet",
        cls="flow-sheet is-open",
    )


def _close_sheet_button() -> object:
    return Button(
        t("flow.sheet_close"),
        cls="flow-btn flow-btn-secondary",
        hx_get="/batch/flow/sheet/close",
        hx_target="#flow-sheet",
        hx_swap="outerHTML",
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
    body: list[object] = [
        Div(
            taric_code_html(getattr(item, "taric_code", None), size="is-lg"),
            style="margin-bottom:8px",
        ),
        P(str(getattr(item, "taric_description", "") or "")),
        Div(t("flow.sheet_taric_why"), cls="flow-label", style="margin:16px 0 8px"),
        P(str(getattr(item, "classification_reasoning", "") or "—")),
    ]
    alternatives = list(getattr(item, "alternatives", ()) or ())
    if alternatives:
        body.append(
            Div(
                t("flow.sheet_taric_alternatives"),
                cls="flow-label",
                style="margin:16px 0 8px",
            )
        )
        for alternative in alternatives[:4]:
            body.append(
                Div(
                    Div(
                        taric_code_html(
                            getattr(alternative, "taric_code", None), size="is-muted"
                        ),
                        flow_badge(t("flow.sheet_taric_rejected"), "muted"),
                        cls="flow-candidate-row",
                    ),
                    Div(
                        str(getattr(alternative, "reasoning", "") or getattr(alternative, "description", "") or ""),
                        cls="flow-candidate-reason",
                    ),
                    cls="flow-candidate",
                )
            )
    body.extend(
        [
            Div(t("flow.sheet_taric_yours"), cls="flow-label", style="margin:16px 0 8px"),
            Form(
                Input(
                    cls="flow-text flow-mono",
                    name="value",
                    value=str(getattr(item, "taric_code", "") or ""),
                ),
                Input(type="hidden", name="kind", value="taric"),
                P(t("flow.sheet_taric_manual_note"), cls="flow-muted", style="margin-top:8px"),
                Button(
                    t("flow.sheet_apply"),
                    type="submit",
                    cls="flow-btn flow-btn-primary",
                    style="margin-top:8px",
                ),
                hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
                hx_target="#flow-draft-body",
                hx_swap="outerHTML",
            ),
        ]
    )
    return _sheet_shell(
        badge=t("flow.sheet_taric_badge"),
        title=t("flow.sheet_taric_title"),
        body=body,
        actions=[_close_sheet_button()],
    )


def render_origin_sheet(job_id: str, item: object) -> object:
    """Render the origin dossier side sheet (origin vs A.TR vs dispatch)."""

    line_number = int(getattr(item, "line_number", 0) or 0)
    origin = str(getattr(item, "origin_country", "") or "—")
    body: list[object] = [
        Div(origin, style="font-size:20px;font-weight:700;color:#0F172A;margin-bottom:8px"),
        flow_banner(t("flow.sheet_origin_atr_warning"), "warn"),
        Div(t("flow.sheet_origin_country"), cls="flow-label", style="margin:16px 0 8px"),
        P(str(getattr(item, "origin_reasoning", "") or "—")),
    ]
    evidence = list(getattr(item, "origin_evidence", ()) or ())
    for entry in evidence[:4]:
        body.append(source_card(t("flow.sheet_origin_evidence"), str(entry)))
    proof = getattr(item, "proof_of_origin", None)
    if proof:
        body.append(
            Div(t("flow.sheet_origin_proof"), cls="flow-label", style="margin:16px 0 8px")
        )
        body.append(P(str(proof)))
    body.extend(
        [
            Div(t("flow.sheet_origin_change"), cls="flow-label", style="margin:16px 0 8px"),
            Form(
                Input(cls="flow-text", name="value", value=origin if origin != "—" else ""),
                Input(type="hidden", name="kind", value="origin"),
                Button(
                    t("flow.sheet_apply"),
                    type="submit",
                    cls="flow-btn flow-btn-primary",
                    style="margin-top:8px",
                ),
                hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
                hx_target="#flow-draft-body",
                hx_swap="outerHTML",
            ),
        ]
    )
    return _sheet_shell(
        badge=t("flow.sheet_origin_badge"),
        title=t("flow.sheet_origin_title"),
        body=body,
        actions=[_close_sheet_button()],
    )


def render_value_sheet(
    job_id: str,
    item: object,
    *,
    worksheet: object | None = None,
) -> object:
    """Render the customs-value ledger side sheet (Art. 70 cascade)."""

    line_number = int(getattr(item, "line_number", 0) or 0)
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

    body: list[object] = [
        Div(
            f"{currency} {_money(customs_value)}",
            style="font-size:20px;font-weight:700;color:#0F172A;margin-bottom:4px",
        ),
        P(t("flow.sheet_value_note"), cls="flow-muted", style="margin:0 0 4px"),
        Div(
            ledger_row(t("flow.sheet_value_invoice"), invoice_value),
            ledger_row(t("flow.sheet_value_freight"), freight or 0, op="+"),
            ledger_row(t("flow.sheet_value_insurance"), insurance or 0, op="+"),
            ledger_row(
                t("flow.sheet_value_total"),
                customs_value,
                total=True,
            ),
            cls="flow-ledger",
        ),
    ]
    breakdown = getattr(item, "duty_breakdown", None)
    if breakdown:
        body.append(P(str(breakdown), cls="flow-muted", style="font-size:12px"))
    body.extend(
        [
            Div(t("flow.sheet_value_manual"), cls="flow-label", style="margin:16px 0 8px"),
            Form(
                Input(
                    cls="flow-text flow-mono",
                    name="value",
                    value=f"{customs_value:.2f}" if customs_value is not None else "",
                ),
                Input(type="hidden", name="kind", value="value"),
                Button(
                    t("flow.sheet_apply"),
                    type="submit",
                    cls="flow-btn flow-btn-primary",
                    style="margin-top:8px",
                ),
                hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
                hx_target="#flow-draft-body",
                hx_swap="outerHTML",
            ),
        ]
    )
    return _sheet_shell(
        badge=t("flow.sheet_value_badge"),
        title=t("flow.sheet_value_title"),
        body=body,
        actions=[_close_sheet_button()],
    )
