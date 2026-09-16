"""Synthetic rendering checks for scoped evidence and reviewer corrections."""

import pytest
from fasthtml.core import to_xml

from app.i18n import get_lang, set_lang, t
from app.pages.batch_flow.diffs import _conflict_card, _missing_card, _source_card
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonSourceValue,
    ComparisonValueOption,
    PacketComparisonField,
)


@pytest.mark.parametrize("language", ["en", "bg"])
def test_role_confirmation_and_calculated_sources(language: str) -> None:
    previous = get_lang()
    set_lang(language)
    try:
        source = ComparisonSourceValue(source_document="origin.pdf", value_text="Synthetic Ltd",
                                       evidence_role="party.exporter")
        field = PacketComparisonField(field_key="party.seller", label_en="Seller", label_bg="Продавач",
            review_reason="party_role_confirmation", sources=[source],
            options=[ComparisonValueOption(option_id="one", value_text="Synthetic Ltd")])
        html = to_xml(_conflict_card("synthetic", field))
        assert t("flow.diffs_party_role_note") in html
        assert t("flow.diffs_exporter_role") in html
        assert t("flow.diffs_missing_badge") not in html
        weight = to_xml(_source_card(ComparisonSourceValue(
            source_document="packing.pdf", value_text="3300 KG", calculated=True)))
        assert t("flow.diffs_calculated_weight") in weight
        corrected = PacketComparisonField(field_key="country.origin_country",
            label_en="Origin", label_bg="Произход", status="missing", selected_value="CN")
        corrected_html = to_xml(_missing_card("synthetic", corrected))
        assert t("flow.diffs_reviewer_origin_title") in corrected_html
        assert t("flow.diffs_missing_title").format(field="Origin" if language == "en" else "Произход") not in corrected_html
        corrected.selected_value = ""
        corrected.review_reason = "origin_evidence_truncated"
        assert t("flow.diffs_origin_evidence_truncated") in to_xml(_missing_card("synthetic", corrected))
    finally:
        set_lang(previous)


def test_same_origin_correction_supersedes_unknown_decision() -> None:
    from app.routes.batch_flow_resolution import (
        apply_diff_value_pick,
        apply_explicit_unknown_origin,
        matrix_selected_values,
    )
    from customs_assistant.batch.models import BatchJob
    from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet
    packet = build_happy_path_golden_packet()
    job = BatchJob(job_id="synthetic-origin-retry", document_bundle=packet.document_bundle)
    assert apply_diff_value_pick(job, field_key="country.origin_country", value="CN", actor_id="reviewer")
    assert apply_explicit_unknown_origin(job, actor_id="reviewer")
    assert "country.origin_country" not in matrix_selected_values(job)
    assert apply_diff_value_pick(job, field_key="country.origin_country", value="CN", actor_id="reviewer")
    assert job.packet_snapshot_ledger.current_snapshot.origin_unknown_decision is None
