"""SET_1 UI and audit export regression tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.audit_pack.export import build_batch_audit_pack_export
from customs_assistant.batch.models import BatchJob, JobStatus

from .batch_set1_helpers import (
    hostalen_line_synthesis,
    hostalen_processed_item,
    hostalen_synthesis,
)


def test_set1_item_detail_panel_renders_classification_evidence_and_rejection() -> None:
    """Reviewer detail panel exposes why 3901 wins and 3917 is rejected."""

    set_lang("en")
    html = to_xml(
        ItemDetailPanel(
            "SET_1_HOSTALEN_HDPE",
            0,
            hostalen_processed_item(),
            decision_synthesis=hostalen_line_synthesis(),
        )
    )
    lower_html = html.lower()

    assert "classification evidence" in lower_html
    assert "hostalen crp 100 black" in lower_html
    assert "hdpe" in lower_html or "polyethylene" in lower_html
    assert "0.959" in html
    assert "bags" in lower_html and "pallets" in lower_html
    assert "39012090" in html
    assert "3901209000" in html
    assert "3917211010" in html
    assert "rejected" in lower_html
    assert "no finished pipe dimensions" in lower_html


def test_set1_item_detail_panel_renders_origin_and_valuation_caveats() -> None:
    """Reviewer detail panel keeps A.TR and DAP valuation caveats visible."""

    set_lang("en")
    html = to_xml(
        ItemDetailPanel(
            "SET_1_HOSTALEN_HDPE",
            0,
            hostalen_processed_item(),
            decision_synthesis=hostalen_line_synthesis(),
        )
    )
    lower_html = html.lower()

    assert "germany" in lower_html or "de" in lower_html
    assert "a.tr" in lower_html
    assert "movement" in lower_html
    assert "not origin proof" in lower_html or "not product-origin proof" in lower_html
    assert "25,712.50 eur" in lower_html
    assert "dap sofia" in lower_html
    assert "no separable post-border deduction" in lower_html
    assert "eu-turkiye customs union" in lower_html
    assert "0% duty" in lower_html


def test_set1_audit_json_embeds_decision_synthesis_selected_rejected_and_evidence() -> None:
    """Audit JSON includes synthesis, evidence rows, and rejected alternative reasoning."""

    synthesis = hostalen_synthesis()
    export = build_batch_audit_pack_export(
        batch=BatchJob(
            job_id="SET_1_HOSTALEN_HDPE",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[hostalen_processed_item()],
        ),
        decision_synthesis=synthesis,
        generated_at=datetime(2026, 6, 17, tzinfo=UTC),
    )
    payload = json.loads(export.json_text)
    line = payload["decision_synthesis"]["line_summaries"][0]
    evidence_values = {entry["value"] for entry in line["evidence_table"]}

    assert line["selected_taric_code"] == "3901209000"
    assert any(alternative["code"] == "3917211010" for alternative in line["rejected_alternatives"])
    assert "0.959 g/cm3" in evidence_values
    assert "935 bags on 17 pallets" in evidence_values
    assert "39012090" in evidence_values
    assert "Germany" in evidence_values
    assert "25712.50 EUR" in evidence_values
    assert "EU-Turkiye customs union (A.TR movement evidence): 0% duty" in evidence_values
    assert "Batch Decision Synthesis" in export.markdown
    assert "Duty treatment: EU-Turkiye customs union (A.TR movement evidence): 0% duty" in export.markdown
