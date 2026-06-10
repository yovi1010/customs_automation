from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.shared.citations import SourceCitationCard, render_source_citation_card
from app.pages.shared.design_system import (
    render_design_panel,
    render_evidence_card,
    render_flush_accordion,
    render_review_control,
    render_risk_badge,
)
from app.pages.chat.fasthtml_routes import FinalityCueRow

ROOT_DIR = Path(__file__).resolve().parents[1]


def test_design_system_tokens_and_component_classes_are_centralized() -> None:
    """SPR-043 CSS exposes canonical DESIGN.md tokens and reusable classes."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text()

    expected_tokens = [
        "--ca-nav-bg: #1E293B;",
        "--ca-canvas: #F8FAFC;",
        "--ca-surface: #FFFFFF;",
        "--ca-border: #E2E8F0;",
        "--ca-action: #2563EB;",
        "--ca-radius-card: 8px;",
        "--ca-radius-control: 6px;",
        "--ca-space-1: 8px;",
        "--ca-space-2: 16px;",
        "--ca-space-3: 24px;",
    ]
    expected_classes = [
        ".ca-panel",
        ".ca-evidence-card",
        ".ca-risk-badge--warning",
        ".ca-risk-badge--danger",
        ".ca-accordion-header",
        ".ca-review-control--primary",
    ]

    for token in expected_tokens:
        assert token in css
    for class_name in expected_classes:
        assert class_name in css


def test_design_system_keeps_legacy_indigo_aliases_on_design_tokens() -> None:
    """Legacy indigo references should resolve through the Action Blue token."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text()

    assert "--vibe-indigo-50: var(--ca-action-soft);" in css
    assert "--vibe-indigo-600: var(--ca-action);" in css
    assert "--vibe-indigo-700: var(--ca-action-hover);" in css


def test_legacy_styles_css_consumes_consolidated_tokens() -> None:
    """Legacy styles.css should consume the custom.css design-token layer."""

    css = (ROOT_DIR / "app" / "assets" / "styles.css").read_text()
    example_hover = css.split(".example-badge:hover {", 1)[1].split("}", 1)[0]

    assert "Canonical DESIGN.md tokens" in css
    assert "var(--ca-action, #2563EB)" in css
    assert "var(--ca-border, #E2E8F0)" in css
    assert "padding: 16px 24px;" in css
    assert "!important" not in example_hover


def test_shared_components_render_reusable_design_classes() -> None:
    """FastHTML design helpers render reusable panel, badge, and control classes."""

    html = to_xml(
        render_design_panel(
            render_evidence_card(
                "Declaration evidence",
                render_risk_badge("Review required", "warning"),
                badge=render_risk_badge("Blocked", "danger"),
            ),
            render_review_control("Approve", tone="primary", icon_cls="bi-check2"),
            title="Review panel",
            subtitle="Human approval required before filing.",
        )
    )

    assert "ca-panel" in html
    assert "ca-panel-title" in html
    assert "Review panel" in html
    assert "ca-evidence-card" in html
    assert "ca-risk-badge--warning" in html
    assert "ca-risk-badge--danger" in html
    assert "ca-review-control--primary" in html


def test_contextual_finality_cues_use_design_system_badges() -> None:
    """Compact AI/reviewer cues should reuse tokenized risk badge classes."""

    set_lang("en")
    html = to_xml(FinalityCueRow())

    assert "vibe-finality-cues" in html
    assert "ca-risk-badge--info" in html
    assert "ca-risk-badge--warning" in html
    assert "AI draft" in html


def test_shared_flush_accordion_preserves_vibe_compatibility_classes() -> None:
    """Shared accordion helper should work with existing vibe accordion CSS/tests."""

    html = to_xml(render_flush_accordion("Legal basis", "legal-basis", "Article 70"))

    assert "ca-accordion-item" in html
    assert "ca-accordion-header" in html
    assert "ca-accordion-content" in html
    assert "vibe-accordion-item" in html
    assert "vibe-accordion-header" in html
    assert "legal-basis" in html
    assert "display:none" in html


def test_source_citation_card_uses_consolidated_evidence_component() -> None:
    """Source citation cards should use the consolidated evidence-card classes."""

    html = to_xml(
        render_source_citation_card(
            SourceCitationCard(
                source_family="origin_treaty",
                title="EU-UK TCA Annex ORIG-2",
                citation_anchor="row 8501",
                effective_date="2021-01-01",
                excerpt="A change of tariff heading is required.",
                confidence=0.88,
                official_url_or_path="https://example.test/orig-2",
                coverage_status="complete",
            )
        )
    )

    assert "source-citation-card" in html
    assert "ca-evidence-card" in html
    assert "ca-evidence-title-link" in html
    assert "ca-evidence-meta-grid" in html
    assert "ca-evidence-excerpt" in html
    assert "ca-risk-badge--success" in html
    assert 'data-source-family="origin_treaty"' in html
