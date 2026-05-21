"""Tests for SPR-023 production TARIC diagnostics dashboard."""

from app.pages.taric_diagnostics.routes import (
    render_taric_diagnostics_page,
    taric_blocking_gaps,
)
from customs_assistant.core.content.validation import (
    ContentBundleDiagnostics,
    TaricMeasureCoverageDiagnostic,
)


def test_taric_diagnostics_dashboard_renders_required_coverage_metrics() -> None:
    """The dashboard exposes the production TARIC coverage dimensions."""

    diagnostics = ContentBundleDiagnostics(
        db_path="content.db",
        manifest_path="manifest.json",
        corpus_version="2026-05-21",
        content_db_schema_version="3",
        blocking_issue_count=2,
        taric_measure_coverage=TaricMeasureCoverageDiagnostic(
            total_measure_count=120,
            code_count=20,
            origin_country_count=14,
            add_cvd_count=3,
            quota_count=4,
            licence_count=5,
            restriction_count=6,
            proof_required_count=7,
            additional_code_count=8,
            validity_start_count=100,
            oj_reference_count=90,
            source_metadata_count=110,
        ),
    )

    html = str(render_taric_diagnostics_page(diagnostics))

    for label in (
        "Production TARIC Diagnostics",
        "Measures",
        "Origin scopes",
        "ADD/CVD",
        "Quotas",
        "Licences",
        "Proof/certificates",
        "Additional codes",
        "Validity dates",
        "OJ references",
        "Source provenance",
        "Blocking Gaps",
        "Blocking issues",
    ):
        assert label in html
    assert "Corpus 2026-05-21" in html
    assert "No blocking TARIC coverage gaps detected" in html


def test_taric_blocking_gaps_flags_zero_coverage_fields() -> None:
    """Zero-coverage TARIC dimensions are visible as blocking gaps."""

    gaps = taric_blocking_gaps(TaricMeasureCoverageDiagnostic())

    assert "No TARIC measures are loaded." in gaps
    assert "Origin-country or geographical-area coverage is missing." in gaps
    assert "ADD/CVD exposure coverage is currently zero." in gaps
    assert "Quota coverage is currently zero." in gaps
    assert "Licence/proof coverage is currently zero." in gaps
    assert "Additional-code coverage is currently zero." in gaps
    assert "Validity-date coverage is missing." in gaps
    assert "Official Journal reference coverage is missing." in gaps
