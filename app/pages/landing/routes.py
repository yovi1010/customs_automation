"""Operational landing dashboard for Customs Assistant."""

from __future__ import annotations

from dataclasses import dataclass

from fasthtml.common import *

from app.components.banner import responsibility_notice
from customs_assistant.core.config import get_config


@dataclass(frozen=True)
class DashboardMetric:
    """Summary metric rendered at the top of the operations dashboard.

    Args:
        label: Short metric label.
        value: Primary value shown to the user.
        detail: Supporting operational context.
        icon: Bootstrap icon class suffix.
        tone: Visual tone class for the metric icon.

    Returns:
        None.

    Raises:
        None.
    """

    label: str
    value: str
    detail: str
    icon: str
    tone: str


@dataclass(frozen=True)
class DashboardRow:
    """A compact dashboard row for reviews, risks, decisions, or warnings.

    Args:
        title: Primary row text.
        detail: Secondary operational context.
        badge: Short status badge.
        tone: Visual tone class for the badge.

    Returns:
        None.

    Raises:
        None.
    """

    title: str
    detail: str
    badge: str
    tone: str


OPEN_REVIEW_ITEMS: tuple[DashboardRow, ...] = (
    DashboardRow(
        title="Low-confidence classifications",
        detail="8 line items need a reviewer before export.",
        badge="Review",
        tone="warning",
    ),
    DashboardRow(
        title="Origin evidence gaps",
        detail="EUR.1, supplier declarations, or direct transport evidence missing.",
        badge="Evidence",
        tone="warning",
    ),
    DashboardRow(
        title="Valuation worksheet checks",
        detail="Freight, insurance, and assists require human confirmation.",
        badge="Worksheet",
        tone="neutral",
    ),
)

BLOCKED_RISKS: tuple[DashboardRow, ...] = (
    DashboardRow(
        title="ADD/CVD exposure cannot be auto-cleared",
        detail="Additional duties need manual source review before filing.",
        badge="Blocked",
        tone="danger",
    ),
    DashboardRow(
        title="Licence or certificate proof is incomplete",
        detail="Do not declare until document evidence is attached.",
        badge="Blocked",
        tone="danger",
    ),
    DashboardRow(
        title="Quota-sensitive measures need date validation",
        detail="Runtime content must be checked against shipment date.",
        badge="Risk",
        tone="warning",
    ),
)

RECENT_DECISIONS: tuple[DashboardRow, ...] = (
    DashboardRow(
        title="Classification candidate accepted",
        detail="Reviewer approved a declaration-ready TARIC candidate.",
        badge="Accepted",
        tone="success",
    ),
    DashboardRow(
        title="Origin preference moved to review",
        detail="Agreement coverage warning was preserved for human sign-off.",
        badge="Review",
        tone="warning",
    ),
    DashboardRow(
        title="Valuation cascade documented",
        detail="Transaction value worksheet captured adjustment rationale.",
        badge="Logged",
        tone="neutral",
    ),
)

COVERAGE_WARNINGS: tuple[DashboardRow, ...] = (
    DashboardRow(
        title="Origin treaty corpus has partial coverage",
        detail="Some agreements may need manual rule-of-origin confirmation.",
        badge="Coverage",
        tone="warning",
    ),
    DashboardRow(
        title="BTI and ECJ context can be sparse for novel goods",
        detail="Use legal citations as support, not as automated filing authority.",
        badge="Legal",
        tone="neutral",
    ),
    DashboardRow(
        title="Runtime TARIC content needs date-aware checks",
        detail="Confirm measures, quotas, certificates, and OJ references before filing.",
        badge="TARIC",
        tone="warning",
    ),
)


def render_landing() -> object:
    """Render the operational dashboard landing page.

    Returns:
        A FastHTML element tree for the landing dashboard.

    Raises:
        None.
    """

    config = get_config()
    metrics = (
        DashboardMetric(
            label="Open review items",
            value="18",
            detail="Classification, origin, and valuation checks queued.",
            icon="clipboard-check",
            tone="blue",
        ),
        DashboardMetric(
            label="Blocked risks",
            value="5",
            detail="Do not file until a human resolves these blockers.",
            icon="exclamation-octagon",
            tone="danger",
        ),
        DashboardMetric(
            label="Recent decisions",
            value="42",
            detail="Reviewer decisions captured for audit traceability.",
            icon="journal-check",
            tone="success",
        ),
        DashboardMetric(
            label="Content version",
            value=f"TARIC {config.taric_version}",
            detail="Runtime regulatory content stamped into assessments.",
            icon="database-check",
            tone="neutral",
        ),
    )

    return Div(
        Style(
            """
            .landing-page-vibe {
                background-color: #F8FAFC;
                color: #0F172A;
                font-family: Inter, Segoe UI, Roboto, sans-serif;
                min-height: calc(100vh - 56px);
                padding: 24px;
            }
            .ops-dashboard-shell {
                max-width: 1200px;
                margin: 0 auto;
            }
            .ops-hero,
            .ops-card,
            .ops-entry-card {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
            }
            .ops-hero {
                display: flex;
                justify-content: space-between;
                gap: 24px;
                padding: 24px;
                margin-bottom: 24px;
            }
            .ops-eyebrow,
            .ops-label {
                color: #64748B;
                font-size: 12px;
                font-weight: 700;
                letter-spacing: 0.04em;
                text-transform: uppercase;
            }
            .ops-title {
                color: #0F172A;
                font-size: 24px;
                font-weight: 700;
                letter-spacing: -0.01em;
                margin: 8px 0;
            }
            .ops-subtitle {
                color: #334155;
                font-size: 14px;
                line-height: 1.5;
                margin: 0;
                max-width: 680px;
            }
            .ops-hero-actions {
                display: flex;
                align-items: flex-start;
                flex-wrap: wrap;
                gap: 8px;
            }
            .ops-primary-action,
            .ops-secondary-action {
                align-items: center;
                border-radius: 6px;
                display: inline-flex;
                font-size: 14px;
                font-weight: 700;
                gap: 8px;
                justify-content: center;
                min-height: 40px;
                padding: 8px 16px;
                text-decoration: none;
                transition: background-color 0.15s ease, border-color 0.15s ease;
                white-space: nowrap;
            }
            .ops-primary-action {
                background: #2563EB;
                border: 1px solid #2563EB;
                color: #FFFFFF;
            }
            .ops-primary-action:hover {
                background: #1D4ED8;
                border-color: #1D4ED8;
                color: #FFFFFF;
            }
            .ops-secondary-action {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                color: #334155;
            }
            .ops-secondary-action:hover {
                background: #F8FAFC;
                border-color: #CBD5E1;
                color: #0F172A;
            }
            .ops-metric-grid,
            .ops-entry-grid {
                display: grid;
                gap: 16px;
                grid-template-columns: repeat(4, minmax(0, 1fr));
                margin-bottom: 24px;
            }
            .ops-card,
            .ops-entry-card {
                padding: 16px;
            }
            .ops-metric-head {
                align-items: center;
                display: flex;
                justify-content: space-between;
                gap: 16px;
                margin-bottom: 16px;
            }
            .ops-icon {
                align-items: center;
                border-radius: 8px;
                display: inline-flex;
                flex-shrink: 0;
                height: 40px;
                justify-content: center;
                width: 40px;
            }
            .ops-icon.blue {
                background: #EFF6FF;
                color: #2563EB;
            }
            .ops-icon.success {
                background: #DCFCE7;
                color: #166534;
            }
            .ops-icon.danger {
                background: #FEE2E2;
                color: #991B1B;
            }
            .ops-icon.neutral {
                background: #F1F5F9;
                color: #475569;
            }
            .ops-value {
                color: #0F172A;
                font-size: 24px;
                font-weight: 700;
                line-height: 1.2;
                margin: 0 0 8px 0;
            }
            .ops-detail {
                color: #64748B;
                font-size: 14px;
                line-height: 1.5;
                margin: 0;
            }
            .ops-main-grid {
                display: grid;
                gap: 24px;
                grid-template-columns: minmax(0, 1.1fr) minmax(0, 0.9fr);
                margin-bottom: 24px;
            }
            .ops-section-title {
                color: #0F172A;
                font-size: 16px;
                font-weight: 700;
                letter-spacing: -0.01em;
                margin: 0 0 16px 0;
            }
            .ops-row-list {
                display: grid;
                gap: 8px;
            }
            .ops-row {
                align-items: flex-start;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                display: flex;
                gap: 16px;
                justify-content: space-between;
                padding: 16px;
            }
            .ops-row-title {
                color: #0F172A;
                font-size: 14px;
                font-weight: 700;
                margin: 0 0 4px 0;
            }
            .ops-badge {
                border-radius: 999px;
                flex-shrink: 0;
                font-size: 12px;
                font-weight: 700;
                padding: 4px 8px;
            }
            .ops-badge.warning {
                background: #FEF9C3;
                color: #854D0E;
            }
            .ops-badge.danger {
                background: #FEE2E2;
                color: #991B1B;
            }
            .ops-badge.success {
                background: #DCFCE7;
                color: #166534;
            }
            .ops-badge.neutral {
                background: #F1F5F9;
                color: #475569;
            }
            .ops-entry-grid {
                grid-template-columns: repeat(2, minmax(0, 1fr));
            }
            .ops-entry-card {
                align-items: flex-start;
                display: flex;
                gap: 16px;
                text-decoration: none;
                transition: border-color 0.15s ease, box-shadow 0.15s ease;
            }
            .ops-entry-card:hover {
                border-color: #93C5FD;
                box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.1);
            }
            .ops-entry-title {
                color: #0F172A;
                font-size: 16px;
                font-weight: 700;
                margin: 0 0 8px 0;
            }
            .ops-entry-link {
                color: #2563EB;
                display: inline-flex;
                font-size: 14px;
                font-weight: 700;
                gap: 8px;
                margin-top: 16px;
            }
            .ops-limitations {
                background-color: #F8FAFC;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 16px;
            }
            @media (max-width: 992px) {
                .ops-hero,
                .ops-main-grid {
                    grid-template-columns: 1fr;
                }
                .ops-hero {
                    flex-direction: column;
                }
                .ops-metric-grid {
                    grid-template-columns: repeat(2, minmax(0, 1fr));
                }
            }
            @media (max-width: 640px) {
                .landing-page-vibe {
                    padding: 16px;
                }
                .ops-metric-grid,
                .ops-entry-grid {
                    grid-template-columns: 1fr;
                }
                .ops-row {
                    flex-direction: column;
                }
            }
            """
        ),
        Div(
            _hero(),
            _metric_grid(metrics),
            Div(
                Div(
                    _section_card("Open Review Items", OPEN_REVIEW_ITEMS),
                    _section_card("Blocked Risks", BLOCKED_RISKS, extra_cls="mt-4"),
                ),
                Div(
                    _section_card("Recent Decisions", RECENT_DECISIONS),
                    _section_card("Coverage Warnings", COVERAGE_WARNINGS, extra_cls="mt-4"),
                ),
                cls="ops-main-grid",
            ),
            _entry_points(),
            responsibility_notice(),
            _limitations_notice(),
            cls="ops-dashboard-shell",
        ),
        cls="landing-page-vibe",
        id="landing-page",
    )


def _hero() -> object:
    """Render the landing dashboard hero."""

    return Div(
        Div(
            Div("Operations Dashboard", cls="ops-eyebrow"),
            H1("Customs operations at a glance", cls="ops-title"),
            P(
                "Start from the work that needs attention: review queues, blocked "
                "filing risks, recent reviewer decisions, content versioning, and "
                "coverage warnings before moving into investigation or batch work.",
                cls="ops-subtitle",
            ),
        ),
        Div(
            A(
                I(cls="bi bi-chat-square-dots"),
                "Start Investigation",
                href="/chat",
                cls="ops-primary-action",
            ),
            A(
                I(cls="bi bi-table"),
                "Open Batch Queue",
                href="/batch",
                cls="ops-secondary-action",
            ),
            cls="ops-hero-actions",
        ),
        cls="ops-hero",
    )


def _metric_grid(metrics: tuple[DashboardMetric, ...]) -> object:
    """Render the dashboard metric grid."""

    return Div(*[_metric_card(metric) for metric in metrics], cls="ops-metric-grid")


def _metric_card(metric: DashboardMetric) -> object:
    """Render one metric card."""

    return Div(
        Div(
            Div(metric.label, cls="ops-label"),
            Div(I(cls=f"bi bi-{metric.icon}"), cls=f"ops-icon {metric.tone}"),
            cls="ops-metric-head",
        ),
        P(metric.value, cls="ops-value"),
        P(metric.detail, cls="ops-detail"),
        cls="ops-card",
    )


def _section_card(
    title: str,
    rows: tuple[DashboardRow, ...],
    extra_cls: str = "",
) -> object:
    """Render a dashboard section containing operational rows."""

    return Div(
        H2(title, cls="ops-section-title"),
        Div(*[_dashboard_row(row) for row in rows], cls="ops-row-list"),
        cls=f"ops-card {extra_cls}".strip(),
    )


def _dashboard_row(row: DashboardRow) -> object:
    """Render one compact operational row."""

    return Div(
        Div(
            P(row.title, cls="ops-row-title"),
            P(row.detail, cls="ops-detail"),
        ),
        Span(row.badge, cls=f"ops-badge {row.tone}"),
        cls="ops-row",
    )


def _entry_points() -> object:
    """Render workflow entry points for investigation and batch queues."""

    return Div(
        A(
            Div(I(cls="bi bi-search"), cls="ops-icon blue"),
            Div(
                H2("Investigation workspace", cls="ops-entry-title"),
                P(
                    "Use chat-driven classification, origin, valuation, BTI, and ECJ "
                    "reasoning for complex or new customs scenarios.",
                    cls="ops-detail",
                ),
                Span("Investigate an item", I(cls="bi bi-arrow-right"), cls="ops-entry-link"),
            ),
            href="/chat",
            cls="ops-entry-card",
        ),
        A(
            Div(I(cls="bi bi-file-earmark-spreadsheet"), cls="ops-icon success"),
            Div(
                H2("Batch review queue", cls="ops-entry-title"),
                P(
                    "Upload documents, verify OCR, classify line items, review "
                    "exceptions, and export declaration-ready workpapers.",
                    cls="ops-detail",
                ),
                Span("Process documents", I(cls="bi bi-arrow-right"), cls="ops-entry-link"),
            ),
            href="/batch",
            cls="ops-entry-card",
        ),
        cls="ops-entry-grid",
    )


def _limitations_notice() -> object:
    """Render the import-scope limitations notice."""

    return Div(
        Div(
            I(
                cls="bi bi-info-circle",
                style="color:#64748B;font-size:16px;margin-right:8px;flex-shrink:0;",
            ),
            Span(
                "Note: This algorithm is currently optimized for import "
                "(transit) customs procedures only.",
                style="font-size:14px;color:#334155;line-height:1.5;",
            ),
            cls="d-flex align-items-start",
        ),
        cls="ops-limitations",
    )
