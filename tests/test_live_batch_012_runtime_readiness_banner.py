"""Focused rendering tests for the reviewer runtime-readiness banner."""

# ruff: noqa: RUF001 -- Bulgarian text intentionally uses Cyrillic characters.

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fasthtml.core import to_xml

from app.components.runtime_readiness import RuntimeReadinessBanner
from app.i18n import set_lang
from customs_assistant.core.config import DeploymentEnvironment
from customs_assistant.core.startup_diagnostics import (
    ProductionReadinessMode,
    ProductionReadinessReport,
    PublicStartupDiagnosticItem,
    RuntimeReadinessFreshness,
    StartupComponent,
    StartupComponentStatus,
    StartupDiagnosticSeverity,
)


def _report(
    mode: ProductionReadinessMode,
    *degraded: StartupComponent,
) -> ProductionReadinessReport:
    """Build the minimum public report needed by the component."""

    return ProductionReadinessReport(
        generated_at=datetime(2026, 7, 14, tzinfo=UTC),
        environment=(
            DeploymentEnvironment.DEVELOPMENT
            if mode is ProductionReadinessMode.DEVELOPER
            else DeploymentEnvironment.PRODUCTION
        ),
        mode=mode,
        production_ready=mode is ProductionReadinessMode.PRODUCTION_READY,
        degraded_components=degraded,
    )


@pytest.mark.parametrize(
    ("lang", "expected_title", "expected_notice"),
    [
        (
            "en",
            "Developer environment — testing only",
            "Capability status does not approve a declaration or remove required human review.",
        ),
        (
            "bg",
            "Среда за разработка — само за тестване",
            "Статусът на системните възможности не одобрява декларация и не премахва задължителния експертен преглед.",
        ),
    ],
)
def test_developer_banner_is_localized_testing_only(
    lang: str,
    expected_title: str,
    expected_notice: str,
) -> None:
    """Developer mode should be blue, explicit, and retain human review."""

    set_lang(lang)
    html = to_xml(RuntimeReadinessBanner(_report(ProductionReadinessMode.DEVELOPER)))

    assert 'data-readiness-mode="developer"' in html
    assert "background:#EFF6FF" in html
    assert expected_title in html
    assert expected_notice in html


@pytest.mark.parametrize(
    ("lang", "expected_title", "expected_product", "expected_origin", "expected_action"),
    [
        (
            "en",
            "Production capabilities need attention",
            "Product master",
            "Origin rules index",
            "Review the affected outputs and restore the listed capabilities before production use.",
        ),
        (
            "bg",
            "Производствените възможности изискват внимание",
            "Продуктов регистър",
            "Индекс на правилата за произход",
            "Прегледайте засегнатите резултати и възстановете изброените възможности преди производствена употреба.",
        ),
    ],
)
def test_degraded_banner_lists_only_fixed_localized_capability_labels(
    lang: str,
    expected_title: str,
    expected_product: str,
    expected_origin: str,
    expected_action: str,
) -> None:
    """Degraded mode should expose reviewer impact, action, and safe labels."""

    set_lang(lang)
    report = _report(
        ProductionReadinessMode.DEGRADED_REVIEW,
        StartupComponent.PRODUCT_MASTER,
        StartupComponent.ORIGIN_INDEX,
    )
    serialized = report.model_dump_json()
    html = to_xml(RuntimeReadinessBanner(report))

    assert 'data-readiness-mode="degraded_review"' in html
    assert 'role="alert"' in html
    assert "background:#FEF9C3" in html
    assert expected_title in html
    assert expected_product in html
    assert expected_origin in html
    assert expected_action in html
    assert serialized not in html
    assert "origin_index" not in html
    assert "product_master" not in html


@pytest.mark.parametrize(
    ("lang", "expected_title", "expected_action"),
    [
        ("en", "Production capabilities available", "Continue with normal reviewer validation."),
        (
            "bg",
            "Производствените възможности са налични",
            "Продължете с обичайния експертен преглед.",
        ),
    ],
)
def test_production_ready_banner_is_compact_and_preserves_review(
    lang: str,
    expected_title: str,
    expected_action: str,
) -> None:
    """Production-ready mode should remain a reviewer aid, not approval."""

    set_lang(lang)
    html = to_xml(
        RuntimeReadinessBanner(_report(ProductionReadinessMode.PRODUCTION_READY))
    )

    assert 'data-readiness-mode="production_ready"' in html
    assert "background:#DCFCE7" in html
    assert "padding:12px 16px" in html
    assert expected_title in html
    assert expected_action in html


@pytest.mark.parametrize(
    ("lang", "expected_title"),
    [
        ("en", "Capability readiness is unavailable"),
        ("bg", "Статусът на системните възможности не е наличен"),
    ],
)
def test_unavailable_report_fails_visible_without_internal_details(
    lang: str,
    expected_title: str,
) -> None:
    """A catastrophic report failure should remain visible to reviewers."""

    set_lang(lang)
    html = to_xml(RuntimeReadinessBanner(None))

    assert 'data-readiness-mode="unavailable"' in html
    assert 'role="alert"' in html
    assert expected_title in html
    assert "traceback" not in html.casefold()


def test_stale_banner_lists_each_component_and_last_successful_check() -> None:
    """Stale results name component state, reviewer impact, action, and age."""

    set_lang("en")
    checked_at = datetime(2026, 7, 17, 12, 30, tzinfo=UTC)
    report = ProductionReadinessReport(
        generated_at=checked_at,
        last_checked_at=checked_at,
        environment=DeploymentEnvironment.PRODUCTION,
        mode=ProductionReadinessMode.DEGRADED_REVIEW,
        production_ready=False,
        freshness=RuntimeReadinessFreshness.STALE,
        refresh_failed_at=datetime(2026, 7, 17, 13, tzinfo=UTC),
        refresh_error_class="RuntimeError",
        components=(
            PublicStartupDiagnosticItem(
                component=StartupComponent.OCR,
                status=StartupComponentStatus.AVAILABLE,
                severity=StartupDiagnosticSeverity.OPTIONAL,
                required=True,
            ),
            PublicStartupDiagnosticItem(
                component=StartupComponent.ORIGIN_INDEX,
                status=StartupComponentStatus.ERROR,
                severity=StartupDiagnosticSeverity.BLOCKING,
                required=True,
            ),
        ),
        degraded_components=(StartupComponent.ORIGIN_INDEX,),
    )

    html = to_xml(RuntimeReadinessBanner(report))

    assert 'data-readiness-mode="stale"' in html
    assert "Last successful check: 2026-07-17 12:30 UTC" in html
    assert "Document OCR service" in html
    assert "Available" in html
    assert "Origin rules index" in html
    assert "Unavailable" in html
    assert "Review impact:" in html
    assert "Reviewer action:" in html
    assert "private" not in html.casefold()
