"""Source-backed duty estimate details for the draft table."""

from decimal import Decimal
from urllib.parse import urlencode

from fasthtml.common import A, Details, Div, Li, P, Span, Summary, Ul

from app.i18n import t
from customs_assistant.batch.duty_estimate import DutyEstimate
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment


def render_duty_estimate(
    estimate: DutyEstimate,
    snapshot: DeclarationTaricEnrichment,
    customs_value: Decimal | None,
) -> object:
    """Render rates, alternatives, arithmetic inputs, and dated source provenance."""

    def money(amount: Decimal | None) -> str:
        return f"{amount:,.2f} {estimate.currency}" if amount is not None else "—"

    def condition_label(condition: str) -> str:
        key, separator, value = condition.partition(":")
        known = {
            "preference_proof",
            "quota_eligibility",
            "suspension_eligibility",
            "customs_union_proof",
            "additional_code",
            "quota",
            "footnote",
        }
        label = t("flow.duty_condition_" + key) if key in known else key
        return label + (": " + value if separator else "")

    components = []
    for component in estimate.components:
        components.append(
            Li(
                Div(
                    t("flow.duty_estimate_" + component.kind),
                    ": ",
                    component.expression,
                    " · ",
                    t("flow.duty_estimate_" + component.status),
                ),
                Div(money(component.amount), cls="flow-mono"),
                Div(t("flow.duty_estimate_adjustment"), ": ", money(component.adjustment))
                if component.adjustment is not None
                else None,
                Div(
                    t("flow.duty_estimate_conditions"),
                    ": ",
                    "; ".join(condition_label(key) for key in component.conditions),
                )
                if component.conditions
                else None,
                Div(t("flow.duty_estimate_regulation"), ": ", component.regulation) if component.regulation else None,
                cls="mb-2",
            )
        )
    context = snapshot.regulatory_context
    url = "https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp?" + urlencode(
        {
            "Lang": "en",
            "Taric": snapshot.taric_code,
            "Area": snapshot.duty_treatment_country or snapshot.origin_country or "",
            "SimDate": context.effective_date.strftime("%Y%m%d") if context.effective_date else "",
        }
    )
    source = snapshot.component_statuses.primary_measure_discovery
    standard = (
        f"{estimate.standard_rate:g}%"
        if estimate.standard_rate is not None
        else next((component.expression for component in estimate.components if component.kind == "standard"), "—")
    )
    return Div(
        Div(t("flow.duty_estimate_standard"), ": ", Span(standard, cls="flow-mono")),
        Div(t("flow.duty_estimate_standard_amount"), ": ", money(estimate.standard_amount)),
        Div(t("flow.duty_estimate_total"), ": ", Span(money(estimate.estimated_amount), cls="fw-semibold flow-mono")),
        Div(t("flow.duty_estimate_total_review"), cls="text-secondary") if estimate.estimated_amount is None else None,
        Details(
            Summary(t("flow.duty_estimate_details")),
            Ul(*components, cls="mt-2 ps-3"),
            *[P(t("flow.duty_estimate_" + notice), cls="mb-1") for notice in estimate.notices],
            P(
                t("flow.duty_estimate_value"),
                ": ",
                str(customs_value) if customs_value is not None else "—",
                " ",
                estimate.currency,
            ),
            P(t("flow.duty_estimate_quantity"), ": ", str(estimate.quantity), " ", estimate.quantity_unit)
            if estimate.quantity is not None
            else None,
            P(t("flow.duty_estimate_net_mass"), ": ", str(estimate.net_mass), " kg")
            if estimate.net_mass is not None
            else None,
            P(t("flow.duty_estimate_rounding")),
            P(
                t("flow.duty_estimate_date"),
                ": ",
                str(context.effective_date or "—"),
                " · ",
                snapshot.taric_code,
                " · ",
                snapshot.origin_country or "—",
                " → ",
                context.destination_country or "—",
            ),
            P(
                t("flow.duty_estimate_lookup_country"),
                ": ",
                snapshot.duty_treatment_country or snapshot.origin_country or "—",
            ),
            P(
                snapshot.measure_source or "TARIC",
                " · ",
                source.source_version,
                " · ",
                str(source.source_retrieved_at or ""),
            ),
            A(t("flow.duty_estimate_source"), href=url, target="_blank", rel="noopener noreferrer"),
            cls="mt-2",
        ),
        cls="small",
        style="min-width:230px;white-space:normal",
    )
