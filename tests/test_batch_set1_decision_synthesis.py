"""SET_1 broker decision synthesis regression tests."""

from __future__ import annotations

import json

from .batch_set1_helpers import hostalen_synthesis


def test_set1_decision_synthesis_serializes_selected_and_rejected_classification() -> None:
    """Synthesis JSON keeps both selected 3901 and rejected 3917 decisions."""

    synthesis = hostalen_synthesis()
    payload = json.loads(synthesis.model_dump_json())
    line = payload["line_summaries"][0]

    assert line["selected_taric_code"] == "3901209000"
    assert "3901" in line["classification_decision"]
    assert any(alternative["code"] == "3917211010" for alternative in line["rejected_alternatives"])
    rejected_reason = line["rejected_alternatives"][0]["reason"].lower()
    assert "dimension" in rejected_reason
    assert "bags" in rejected_reason or "pallets" in rejected_reason


def test_set1_decision_synthesis_reasoning_uses_evidence_not_source_code_alone() -> None:
    """Classification reasoning cites density, presentation, and absence of article evidence."""

    line = hostalen_synthesis().line_summaries[0]
    reasoning = f"{line.classification_decision} {line.classification_reasoning}".lower()

    assert "density" in reasoning
    assert "0.959" in reasoning
    assert "3901.20" in reasoning
    assert "no finished pipe dimensions" in reasoning
    assert "source document says so" not in reasoning


def test_set1_decision_synthesis_evidence_table_contains_broker_decisive_facts() -> None:
    """Evidence table carries classification, origin, valuation, and A.TR caveats."""

    synthesis = hostalen_synthesis()
    entries = {(entry.domain, entry.fact_key): entry for entry in synthesis.evidence_table}

    assert entries[("classification", "density")].value == "0.959 g/cm3"
    assert entries[("packing", "physical_presentation")].value == "935 bags on 17 pallets"
    assert entries[("classification", "document_hs")].value == "39012090"
    assert entries[("origin", "origin_country")].value == "Germany"
    assert entries[("valuation", "customs_value")].value == "25712.50 EUR"
    assert entries[("origin", "atr_legal_function")].used_for_decision is False
    assert "not product-origin proof" in entries[("origin", "atr_legal_function")].note


def test_set1_decision_synthesis_has_no_blockers_and_keeps_dap_warning() -> None:
    """The golden case is ready while preserving the non-blocking DAP caveat."""

    synthesis = hostalen_synthesis()

    assert synthesis.remaining_blockers == []
    assert synthesis.line_summaries[0].blockers == []
    assert synthesis.line_summaries[0].readiness_status == "ready"
    assert any("DAP Sofia" in warning for warning in synthesis.warnings)
