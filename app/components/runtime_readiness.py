"""Reviewer-facing runtime capability readiness banner."""

from __future__ import annotations

from datetime import UTC

from fasthtml.common import Div, I, Li, Span, Strong, Ul

from app.i18n import t
from customs_assistant.core.config import DeploymentEnvironment
from customs_assistant.core.startup_diagnostics import (
    ProductionReadinessMode,
    ProductionReadinessReport,
    RuntimeReadinessFreshness,
    StartupComponent,
    StartupComponentStatus,
)

_COMPONENT_LABEL_KEYS: dict[StartupComponent, str] = {
    StartupComponent.PRODUCT_MASTER: "runtime_readiness.component.product_master",
    StartupComponent.ORIGIN_INDEX: "runtime_readiness.component.origin_index",
    StartupComponent.OCR: "runtime_readiness.component.ocr",
    StartupComponent.LLM: "runtime_readiness.component.llm",
    StartupComponent.TARIC_CONTENT: "runtime_readiness.component.taric_content",
    StartupComponent.SCHEMA_RELEASE: "runtime_readiness.component.schema_release",
    StartupComponent.ECJ_LOCAL_INDEX: "runtime_readiness.component.ecj_local_index",
    StartupComponent.BTI_DUCKDB: "runtime_readiness.component.bti_duckdb",
}


def RuntimeEnvironmentPill(environment: DeploymentEnvironment) -> object | None:
    """Render the compact global warning for a non-production environment."""

    if environment is not DeploymentEnvironment.DEVELOPMENT:
        return None
    return Span(
        I(cls="bi bi-beaker", aria_hidden="true"),
        Span(t("runtime_readiness.developer.pill")),
        id="runtime-environment-pill",
        cls="runtime-environment-pill",
        title=t("runtime_readiness.developer.impact"),
        role="status",
        data_readiness_mode=ProductionReadinessMode.DEVELOPER.value,
    )


def RuntimeReadinessBanner(report: ProductionReadinessReport | None) -> object | None:
    """Render content-safe runtime capability status for declaration reviewers.

    Args:
        report: Public readiness contract, or ``None`` when the check failed.

    Returns:
        A localized FastHTML banner for the current readiness mode.
    """

    if report is None:
        return _banner(
            mode="unavailable",
            title=t("runtime_readiness.unavailable.title"),
            impact=t("runtime_readiness.unavailable.impact"),
            action=t("runtime_readiness.unavailable.action"),
            icon="bi bi-exclamation-octagon",
            role="alert",
            colors=("#FEF9C3", "#FDE68A", "#854D0E"),
        )

    if report.freshness is RuntimeReadinessFreshness.STALE:
        return _banner(
            mode="stale",
            title=t("runtime_readiness.stale.title"),
            impact=t("runtime_readiness.stale.impact"),
            action=t("runtime_readiness.stale.action"),
            icon="bi bi-clock-history",
            role="alert",
            colors=("#FEF9C3", "#FDE68A", "#854D0E"),
            component_list=_component_status_list(report),
            last_checked=_last_checked_text(report),
        )

    if report.mode is ProductionReadinessMode.DEVELOPER:
        return None

    if report.mode is ProductionReadinessMode.PRODUCTION_READY:
        return _banner(
            mode=report.mode,
            title=t("runtime_readiness.production_ready.title"),
            impact=t("runtime_readiness.production_ready.impact"),
            action=t("runtime_readiness.production_ready.action"),
            icon="bi bi-check-circle",
            role="status",
            colors=("#DCFCE7", "#BBF7D0", "#166534"),
            compact=True,
        )

    return _banner(
        mode=report.mode,
        title=t("runtime_readiness.degraded.title"),
        impact=t("runtime_readiness.degraded.impact"),
        action=t("runtime_readiness.degraded.action"),
        icon="bi bi-exclamation-triangle",
        role="alert",
        colors=("#FEF9C3", "#FDE68A", "#854D0E"),
        component_list=_component_status_list(report),
    )


def _degraded_component_labels(report: ProductionReadinessReport) -> tuple[str, ...]:
    """Return stable localized labels without exposing diagnostic details."""

    label_keys = tuple(
        dict.fromkeys(
            _COMPONENT_LABEL_KEYS.get(
                component,
                "runtime_readiness.component.other",
            )
            for component in report.degraded_components
        )
    )
    return tuple(t(key) for key in label_keys)


def _component_status_list(report: ProductionReadinessReport) -> object | None:
    """Render each checked capability with safe reviewer impact and action text."""

    if report.components:
        rows = []
        for item in report.components:
            label = t(
                _COMPONENT_LABEL_KEYS.get(
                    item.component,
                    "runtime_readiness.component.other",
                )
            )
            if item.status is StartupComponentStatus.AVAILABLE:
                rows.append(
                    Li(
                        Strong(label),
                        f" — {t('runtime_readiness.component_status.available')}",
                    )
                )
                continue
            rows.append(
                Li(
                    Strong(label),
                    f" — {t('runtime_readiness.component_status.unavailable')}. ",
                    Span(
                        Strong(t("runtime_readiness.impact_label")),
                        f" {t('runtime_readiness.component_status.degraded_impact')} ",
                    ),
                    Span(
                        Strong(t("runtime_readiness.action_label")),
                        f" {t('runtime_readiness.component_status.degraded_action')}",
                    ),
                )
            )
    else:
        rows = [Li(label) for label in _degraded_component_labels(report)]
    return (
        Ul(
            *rows,
            cls="mb-2 ps-4",
            aria_label=t("runtime_readiness.degraded.components_label"),
        )
        if rows
        else None
    )


def _last_checked_text(report: ProductionReadinessReport) -> str | None:
    """Return a localized, minute-precision last-successful-check label."""

    if report.last_checked_at is None:
        return None
    timestamp = report.last_checked_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return f"{t('runtime_readiness.stale.last_checked_label')} {timestamp}"


def _banner(
    *,
    mode: ProductionReadinessMode | str,
    title: str,
    impact: str,
    action: str,
    icon: str,
    role: str,
    colors: tuple[str, str, str],
    compact: bool = False,
    component_list: object | None = None,
    last_checked: str | None = None,
) -> object:
    """Build one consistent banner surface for a readiness mode."""

    background, border, foreground = colors
    detail = (
        Span(
            impact,
            " ",
            Strong(t("runtime_readiness.action_label")),
            f" {action}",
            cls="d-block",
        )
        if compact
        else Div(
            Span(
                Strong(t("runtime_readiness.impact_label")),
                f" {impact}",
                cls="d-block mb-2",
            ),
            component_list,
            Span(last_checked, cls="d-block mb-2") if last_checked else None,
            Span(
                Strong(t("runtime_readiness.action_label")),
                f" {action}",
                cls="d-block",
            ),
        )
    )
    return Div(
        Div(
            I(
                cls=f"{icon} flex-shrink-0",
                style=f"color:{foreground};font-size:1rem;margin-top:2px;",
                aria_hidden="true",
            ),
            Div(
                Strong(title, cls="d-block mb-1", style="color:#0F172A;"),
                detail,
                Span(
                    t("runtime_readiness.human_review_notice"),
                    cls="d-block mt-2",
                    style="font-size:0.75rem;color:#475569;",
                ),
                cls="flex-grow-1",
            ),
            cls="d-flex align-items-start gap-3",
        ),
        id="runtime-readiness-banner",
        cls="runtime-readiness-banner workflow-content",
        role=role,
        aria_live="polite",
        data_readiness_mode=mode.value if isinstance(mode, ProductionReadinessMode) else mode,
        style=(
            f"background:{background};border:1px solid {border};color:{foreground};"
            f"border-radius:8px;padding:{'12px 16px' if compact else '16px'};"
            "font-size:0.875rem;line-height:1.5;margin-bottom:24px;"
        ),
    )
