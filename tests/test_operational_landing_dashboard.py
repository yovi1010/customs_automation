"""Tests for the SPR-044 operational landing dashboard."""

from fasthtml.core import to_xml

from app.pages.landing.routes import render_landing


def test_landing_renders_operational_dashboard_sections() -> None:
    """Landing should expose the operational review dashboard, not just mode cards."""

    html = to_xml(render_landing())

    assert "Operations Dashboard" in html
    assert "Open review items" in html
    assert "Blocked risks" in html
    assert "Recent decisions" in html
    assert "Content version" in html
    assert "Coverage Warnings" in html
    assert "Low-confidence classifications" in html
    assert "ADD/CVD exposure cannot be auto-cleared" in html
    assert "Origin treaty corpus has partial coverage" in html


def test_landing_keeps_investigation_and_batch_entry_points() -> None:
    """Dashboard cards should still route users into chat and batch workflows."""

    html = to_xml(render_landing())

    assert "Investigation workspace" in html
    assert "Batch review queue" in html
    assert 'href="/chat"' in html
    assert 'href="/batch"' in html


def test_landing_displays_runtime_taric_content_version() -> None:
    """Dashboard should show the configured content version for audit context."""

    html = to_xml(render_landing())

    assert "TARIC 2026-01-01" in html
    assert "Runtime regulatory content stamped into assessments." in html
