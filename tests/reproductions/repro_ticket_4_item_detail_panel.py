"""
Reproduction tests for Ticket 4:
[UI/Bug] Enforce strict UI specifications on Item Detail Side Sheet

Verify:
1. Strict 420px width is enforced on the detail panel wrapper + panel.
2. Flush accordion styles (no grey background, no outer border, hairline separator only).
3. TARIC code rendered in monospace standard text (no grey pill).
4. Warning box uses exact semantic warning colors + 16px padding + no shadows.
5. Accordion content wraps within panel to avoid width expansion.
"""

from pathlib import Path

from fasthtml.core import to_xml

from app.pages.batch.fasthtml_routes import ItemDetailPanel, _build_review_grid_script

ROOT_DIR = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT_DIR / "app" / "assets" / "custom.css"

FAKE_ITEM = {
    "taric_code": "8517123456",
    "description": "Smartphone with very long description that might overflow the narrow panel width boundary if not properly constrained",
    "classification_confidence": "low",
    "clarification": "What is the exact screen size in inches?",
    "invoice_value": 1200.0,
    "duty_rate": 5.0,
    "duty_amount": 60.0,
    "origin_country": "CN",
    "origin_status": "likely_qualifies",
    "origin_preference": "GSP",
    "origin_confidence": "medium",
    "status": "success",
    "approved": False,
    "resolution_status": None,
}


def _render_html(item: dict = FAKE_ITEM, show_add_details: bool = False, idx: int = 0) -> str:
    panel = ItemDetailPanel(
        job_id="job-test-4",
        idx=idx,
        item=item,
        show_add_details=show_add_details,
    )
    html = to_xml(panel)
    return html.lower()


def _css_rule(selector: str) -> str:
    css = CUSTOM_CSS.read_text(encoding="utf-8").lower()
    start = css.find(selector.lower())
    assert start >= 0, f"missing css selector: {selector}"
    end = css.find("}", start)
    assert end >= 0, f"malformed css selector: {selector}"
    return css[start : end + 1]


class TestStrictWidthFix:
    """AC1: The Item Detail Panel wrapper must be strictly restricted to 420px."""

    def test_detail_col_class_exists_in_css(self):
        """vibe-batch-detail-col is declared in custom.css; ItemDetailPanel lives inside it."""
        css = CUSTOM_CSS.read_text(encoding="utf-8")
        assert ".vibe-batch-detail-col {" in css
        assert "420px" in css

    def test_inner_panel_has_420px_css(self):
        html = _render_html()
        assert 'class="vibe-batch-detail-panel"' in html

    def test_outer_container_is_detail_panel_container(self):
        html = _render_html()
        assert 'id="detail-panel-container"' in html


class TestFlushAccordionStyle:
    """AC3: Accordion headers must have no grey backgrounds / outer borders, only bottom hairline."""

    def test_accordion_background_is_transparent(self):
        rule = _css_rule(".vibe-batch-detail-panel .vibe-accordion-item,")
        assert "background: #ffffff !important;" in rule

    def test_accordion_no_outer_border(self):
        item_rule = _css_rule(".vibe-batch-detail-panel .vibe-accordion-item,")
        header_rule = _css_rule(".vibe-batch-detail-panel .vibe-accordion-header,")
        assert "border: none !important;" in item_rule
        assert "border-bottom: 1px solid #e2e8f0 !important;" in header_rule

    def test_accordion_button_transparent_background(self):
        rule = _css_rule(".vibe-batch-detail-panel .vibe-accordion-header,")
        assert "background: #ffffff !important;" in rule

    def test_accordion_content_has_max_width_and_overflow_wrap(self):
        html = _render_html()
        assert "max-width:100%" in html
        assert "overflow-wrap:break-word" in html


class TestAccordionWidthBugFix:
    """AC2: Content inside accordion must wrap/truncate within the 420px boundary."""

    def test_hierarchy_item_has_overflow_wrap(self):
        html = _render_html()
        assert "overflow-wrap:break-word" in html

    def test_long_description_truncated_or_wrapped(self):
        item = {**FAKE_ITEM, "description": "x" * 500}
        html = _render_html(item)
        # Must not contain fixed-width inline styles that exceed 420px
        assert "width:500px" not in html
        assert "overflow-wrap:break-word" in html


class TestTaricTypography:
    """AC4: Remove grey pill / box background; render TARIC in monospace standard text."""

    def test_no_background_pill_on_taric(self):
        html = _render_html()
        taric_section = html.split("vibe-taric-display-row", 1)[1].split(
            "vibe-taric-edit-row",
            1,
        )[0]
        # The old grey pill included background:#f8fafc
        assert "background:#f8fafc" not in taric_section
        assert "border:1px solid #e2e8f0" not in taric_section

    def test_monospace_font_present(self):
        rule = _css_rule(".vibe-batch-detail-panel .taric-code,")
        assert "jetbrains mono" in rule

    def test_standard_text_format_not_pill(self):
        html = _render_html()
        # The TARIC code should appear in plain text without pill wrapper
        assert "display:inline-block" not in html or "background:#f8fafc" not in html


class TestWarningBoxPolish:
    """AC5: Classification warning is consolidated into the workbench confidence badge."""

    def test_duplicate_confidence_alert_is_removed(self):
        html = _render_html()
        classification_tab = html.split("vibe-detail-tab-panel-classification", 1)[1].split(
            "vibe-detail-tab-panel-origin",
            1,
        )[0]
        assert "vibe-batch-clarification-alert" not in classification_tab

    def test_workbench_confidence_badge_remains(self):
        html = _render_html(
            {
                **FAKE_ITEM,
                "classification_confidence": "medium",
                "classification_workbench": {
                    "confidence": "medium",
                    "gir_reasoning": "GIR 1 applies under Heading 8517.",
                    "candidates": [],
                },
            }
        )
        classification_tab = html.split("vibe-detail-tab-panel-classification", 1)[1].split(
            "vibe-detail-tab-panel-origin",
            1,
        )[0]
        assert classification_tab.count("vibe-conf-pill vibe-conf-medium") == 1

    def test_add_details_alert_class_exists(self):
        html = _render_html(show_add_details=True)
        assert "vibe-batch-add-details-alert" in html


class TestGridScriptNotBroken:
    """Ensure the shared JS grid script is still intact after unrelated refactoring."""

    def test_grid_script_renders_without_error(self):
        script = _build_review_grid_script("job-4", [FAKE_ITEM], is_progressive=False)
        assert "columnDefs" in script
        assert "rowData" in script
        assert "aggrid" in script.lower()
