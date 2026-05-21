"""FastHTML page for production TARIC diagnostics."""

from __future__ import annotations

from fasthtml.common import *

from customs_assistant.core.config import get_config
from customs_assistant.core.content.validation import (
    ContentBundleDiagnostics,
    TaricMeasureCoverageDiagnostic,
    validate_content_bundle,
)


def load_taric_diagnostics() -> ContentBundleDiagnostics:
    """Load production content diagnostics from configured content paths.

    Returns:
        Current content-bundle diagnostics for the configured runtime bundle.
    """

    config = get_config()
    return validate_content_bundle(
        config.regulatory_content_db_path,
        config.regulatory_content_manifest_path,
        data_dir=config.regulatory_content_dir,
    )


def taric_blocking_gaps(
    coverage: TaricMeasureCoverageDiagnostic,
) -> list[str]:
    """Return production TARIC coverage gaps that should block blind reliance.

    Args:
        coverage: TARIC measure coverage counters.

    Returns:
        Human-readable blocking or high-risk coverage gaps.
    """

    gaps: list[str] = []
    if coverage.total_measure_count == 0:
        gaps.append("No TARIC measures are loaded.")
    if coverage.origin_country_count == 0:
        gaps.append("Origin-country or geographical-area coverage is missing.")
    if coverage.add_cvd_count == 0:
        gaps.append("ADD/CVD exposure coverage is currently zero.")
    if coverage.quota_count == 0:
        gaps.append("Quota coverage is currently zero.")
    if coverage.licence_count == 0 and coverage.proof_required_count == 0:
        gaps.append("Licence/proof coverage is currently zero.")
    if coverage.additional_code_count == 0:
        gaps.append("Additional-code coverage is currently zero.")
    if coverage.validity_start_count == 0:
        gaps.append("Validity-date coverage is missing.")
    if coverage.oj_reference_count == 0:
        gaps.append("Official Journal reference coverage is missing.")
    return gaps


def render_taric_diagnostics_page(
    diagnostics: ContentBundleDiagnostics,
) -> object:
    """Render the production TARIC diagnostics dashboard.

    Args:
        diagnostics: Content-bundle diagnostics from validation.

    Returns:
        FastHTML element tree for the diagnostics dashboard.
    """

    coverage = diagnostics.taric_measure_coverage
    gaps = taric_blocking_gaps(coverage)
    return Div(
        Style(
            """
            .taric-diagnostics-shell {
                background: #F8FAFC;
                min-height: calc(100vh - 56px);
                padding: 24px;
                font-family: Inter, Segoe UI, Roboto, sans-serif;
                color: #0F172A;
            }
            .taric-diagnostics-hero,
            .taric-diagnostics-card {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
            }
            .taric-diagnostics-hero {
                padding: 24px;
                margin-bottom: 24px;
            }
            .taric-diagnostics-title {
                font-size: 24px;
                font-weight: 700;
                margin-bottom: 8px;
            }
            .taric-diagnostics-subtitle {
                color: #64748B;
                font-size: 14px;
                line-height: 1.5;
                margin: 0;
            }
            .taric-diagnostics-grid {
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(184px, 1fr));
                gap: 16px;
            }
            .taric-diagnostics-card {
                padding: 16px;
            }
            .taric-diagnostics-label {
                color: #64748B;
                font-size: 12px;
                font-weight: 600;
                letter-spacing: 0.04em;
                text-transform: uppercase;
                margin-bottom: 8px;
            }
            .taric-diagnostics-value {
                font-size: 24px;
                font-weight: 700;
                margin: 0;
            }
            .taric-diagnostics-gap {
                background: #FEF9C3;
                color: #854D0E;
                border: 1px solid #FDE68A;
                border-radius: 8px;
                padding: 12px 16px;
                margin-bottom: 8px;
                font-size: 14px;
            }
            .taric-diagnostics-ok {
                background: #DCFCE7;
                color: #166534;
                border: 1px solid #BBF7D0;
                border-radius: 8px;
                padding: 12px 16px;
                font-size: 14px;
            }
            .taric-diagnostics-mono {
                font-family: JetBrains Mono, SF Mono, monospace;
                word-break: break-all;
            }
            """
        ),
        Div(
            H1("Production TARIC Diagnostics", cls="taric-diagnostics-title"),
            P(
                "Measure coverage, origin-country scope, review-control coverage, validity, "
                "Official Journal references, and blocking data gaps for the runtime content bundle.",
                cls="taric-diagnostics-subtitle",
            ),
            P(
                f"Corpus {diagnostics.corpus_version or 'unknown'}; DB schema "
                f"{diagnostics.content_db_schema_version or diagnostics.schema_version or 'unknown'}",
                cls="taric-diagnostics-subtitle taric-diagnostics-mono mt-2",
            ),
            cls="taric-diagnostics-hero",
        ),
        Div(
            _metric_card("Measures", coverage.total_measure_count),
            _metric_card("Goods codes", coverage.code_count),
            _metric_card("Origin scopes", coverage.origin_country_count),
            _metric_card("ADD/CVD", coverage.add_cvd_count),
            _metric_card("Quotas", coverage.quota_count),
            _metric_card("Licences", coverage.licence_count),
            _metric_card("Proof/certificates", coverage.proof_required_count),
            _metric_card("Restrictions", coverage.restriction_count),
            _metric_card("Additional codes", coverage.additional_code_count),
            _metric_card("Validity dates", coverage.validity_start_count),
            _metric_card("OJ references", coverage.oj_reference_count),
            _metric_card("Source provenance", coverage.source_metadata_count),
            cls="taric-diagnostics-grid",
        ),
        Div(
            H2("Blocking Gaps", cls="h5 mb-3"),
            *[Div(gap, cls="taric-diagnostics-gap") for gap in gaps]
            or [Div("No blocking TARIC coverage gaps detected.", cls="taric-diagnostics-ok")],
            cls="taric-diagnostics-card mt-4",
        ),
        Div(
            H2("Bundle Validation", cls="h5 mb-3"),
            _metric_card("Blocking issues", diagnostics.blocking_issue_count),
            _metric_card("Validated tables", len(diagnostics.table_checks)),
            _metric_card("Checksum checks", len(diagnostics.source_checksum_checks)),
            cls="taric-diagnostics-grid mt-4",
        ),
        cls="taric-diagnostics-shell",
    )


def _metric_card(label: str, value: int | str | None) -> object:
    """Render a compact diagnostics metric card."""

    return Div(
        Div(label, cls="taric-diagnostics-label"),
        P(str(value if value is not None else "unknown"), cls="taric-diagnostics-value"),
        cls="taric-diagnostics-card",
    )
