"""Focused regressions for the compact, decision-first Differences screen."""

from __future__ import annotations

from types import SimpleNamespace

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.diffs import render_flow_diffs_page
from app.pages.batch_flow.ui import FLOW_CSS


def _source(
    name: str,
    excerpt: str,
    *,
    option_id: str = "packages-22",
    suggested: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        source_document=name,
        source_file_id=7,
        page_range=[1],
        value_text="22",
        excerpt=excerpt,
        option_id=option_id,
        suggested=suggested,
        calculated=False,
        evidence_role="",
    )


def _matrix(*, selected: str = "") -> SimpleNamespace:
    sources = (
        _source("CMR.pdf", "22 PALLET", suggested=True),
        _source("COMMERCIAL INVOICE.pdf", "Quantity Only: 22 Bigbag"),
        _source("PACKING LIST.pdf", "20 packages", option_id="packages-20"),
    )
    option = SimpleNamespace(
        option_id="packages-22",
        value_text="22",
        source_documents=("CMR.pdf", "COMMERCIAL INVOICE.pdf"),
        suggested=True,
        note="Supported by 2 documents.",
    )
    second_option = SimpleNamespace(
        option_id="packages-20",
        value_text="20",
        source_documents=("PACKING LIST.pdf",),
        suggested=False,
        note="",
    )
    field = SimpleNamespace(
        field_key="package.package_count",
        label_en="Packages",
        label_bg="Колети",
        status="mismatch",
        selected_value=selected,
        agreed_value="",
        required=True,
        review_reason="",
        sources=sources,
        options=(option, second_option),
    )
    return SimpleNamespace(fields=(field,))


def test_diffs_candidate_is_one_clickable_evidence_row() -> None:
    """One candidate value should appear as a compact row with source chips."""

    set_lang("en")
    html = to_xml(render_flow_diffs_page("job-design", _matrix()))

    assert 'class="flow-conflict-title">Packages</strong>' in html
    assert "Documents disagree on: Packages" not in html
    assert 'class="flow-choice-value">22</strong>' in html
    assert html.count('class="flow-source-chip"') == 3
    assert 'role="button"' not in html
    assert "0 of 1 resolved" in html


def test_diffs_footer_progress_updates_when_choice_is_saved() -> None:
    """The persistent footer should expose completion, not generic instructions."""

    set_lang("en")
    html = to_xml(render_flow_diffs_page("job-design", _matrix(selected="22")))

    assert "1 of 1 resolved" in html
    assert 'hx-post="/batch/flow/job-design/proceed"' in html


def test_flow_footer_buttons_align_and_diffs_workspace_stays_visible() -> None:
    """Footer controls align globally and Diffs owns a scrollable viewport."""

    assert ".flow-footer-bar .flow-btn" in FLOW_CSS
    assert "margin: 0 !important" in FLOW_CSS
    assert "height: 40px" in FLOW_CSS
    assert "#flow-root:has(#flow-diffs-body)" in FLOW_CSS
    assert "height: calc(100dvh - 56px)" in FLOW_CSS
    assert "#flow-diffs-body > .flow-stage { max-width: 1000px" in FLOW_CSS
    assert ".flow-diff-option:has(.flow-radio:checked)" in FLOW_CSS


def test_selected_option_has_no_redundant_saved_footer() -> None:
    set_lang("en")
    html = to_xml(render_flow_diffs_page("job-design", _matrix(selected="22")))
    assert 'class="flow-pad">Saved for the draft:' not in html
    assert "+ Enter another value manually" in html
    assert ".flow-diff-option:has(.flow-radio:checked) { background: #EFF6FF; box-shadow:" not in FLOW_CSS


def test_matched_sources_have_clean_names_and_page_references() -> None:
    from app.pages.batch_flow.diffs import _matched_row

    set_lang("en")
    field = _matrix().fields[0]
    field.sources[0].source_document = "CMR.pdf#pages=1"
    html = to_xml(_matched_row(field))
    assert "#pages=" not in html
    assert "CMR.pdf (p. 1)" in html
    assert "grid-template-columns: 240px 1fr auto" in FLOW_CSS


def test_single_source_values_are_compact_with_opt_in_evidence_and_edits() -> None:
    from bs4 import BeautifulSoup

    set_lang("en")
    matrix = _matrix()
    field = matrix.fields[0]
    field.status = "not_checked"
    field.sources = field.sources[:1]
    doc = BeautifulSoup(to_xml(render_flow_diffs_page("job-design", matrix)), "html.parser")
    table = doc.select_one(".flow-single-source-table")
    assert table is not None
    assert len(table.select("tbody tr")) == 1
    assert not table.select(".flow-src-card")
    assert table.select_one("details.flow-evidence-quote:not([open])")
    assert table.select_one("td:nth-child(2) input[form]")
    assert table.select_one("td:nth-child(4) button[type=submit]")
    assert len(table.select("th")) == 4


def test_continue_buttons_and_partial_updates_bind_the_displayed_revision() -> None:
    import json

    from bs4 import BeautifulSoup

    from app.pages.batch_flow.diffs import origin_pick_status_partial, render_flow_diffs_pick_html
    from app.pages.batch_flow.scan import ScanView, render_flow_scan_page

    matrix = _matrix(selected="22")
    renders = [
        to_xml(render_flow_diffs_page("job-design", matrix, expected_revision=7)),
        render_flow_diffs_pick_html("job-design", matrix, expected_revision=7),
        origin_pick_status_partial("job-design", matrix, expected_revision=7),
        to_xml(render_flow_scan_page(ScanView(phase="ready_draft", job_id="job-design", review_revision=7))),
    ]
    for html in renders:
        doc = BeautifulSoup(html, "html.parser")
        button = doc.select_one('button[hx-post$="/proceed"], button[hx-post$="/scan/continue"]')
        values = json.loads(button["hx-vals"])
        assert values["expected_revision"] == 7
        assert values["approve_calculation"] == "yes"
