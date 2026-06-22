"""UI and audit surfaces for broker-style batch decision synthesis."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.audit_pack.export import build_batch_audit_pack_export
from customs_assistant.batch.decision_synthesis import (
    BatchDecisionSynthesis,
    BatchLineDecisionSynthesis,
    EvidenceTableEntry,
    RejectedAlternativeSynthesis,
)
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.batch.origin_results import DutyTreatmentResult
from customs_assistant.core.models import Alternative, ConfidenceLevel


def _hostalen_item() -> ProcessedLineItem:
    """Return a SET_1-like processed item for UI and audit tests."""

    return ProcessedLineItem(
        line_number=1,
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        taric_code="3901209000",
        taric_description="Polyethylene having a specific gravity of 0.94 or more",
        classification_confidence=ConfidenceLevel.HIGH,
        classification_reasoning=(
            "Heading 3901 applies because the goods are polymers of ethylene "
            "in primary form."
        ),
        alternatives=[
            Alternative(
                code="3917211010",
                description="Rigid tubes, pipes and hoses of polymers of ethylene",
                reason_rejected=(
                    "Rejected because there are no finished pipe dimensions, "
                    "pieces, coils, bundles, lengths, or diameters; goods are "
                    "bags/pallets of HDPE material."
                ),
            )
        ],
        origin_country="DE",
        origin_evidence=[
            "Certificate of origin states Germany / DE.",
            "A.TR movement/free-circulation evidence, not origin proof.",
        ],
        invoice_value=25712.50,
        customs_value=25712.50,
        currency="EUR",
        incoterm="DAP Sofia",
        valuation_method_used="transaction value / Method A",
        duty_rate=0.0,
        duty_amount=0.0,
        duty_treatment_basis=EU_TR_CUSTOMS_UNION_ATR,
        duty_treatment_result=DutyTreatmentResult(
            line_id="decl-line-001",
            route="customs_union",
            status="selected",
            treatment_name="EU-Turkiye customs union (A.TR)",
            duty_rate=0,
            duty_amount=0,
            treatment_basis=EU_TR_CUSTOMS_UNION_ATR,
            evidence=["A.TR movement certificate"],
            evidence_used=["proof=A.TR"],
            notes=["A.TR is movement/free-circulation evidence, not proof of product origin."],
        ),
        duty_breakdown="Duty treatment: EU-Turkiye customs union (A.TR movement evidence): 0% duty.",
        regulatory_warnings=[
            "DAP Sofia includes delivery to Sofia; no separable post-border deduction was evidenced."
        ],
        classification_candidate_confirmed=True,
        status=ItemStatus.SUCCESS,
    )


def _hostalen_line_synthesis() -> BatchLineDecisionSynthesis:
    """Return a SET_1-like broker decision synthesis for one line."""

    evidence_table = [
        EvidenceTableEntry(
            domain="classification",
            fact_key="goods.trade_name",
            value="Hostalen CRP 100 Black",
            source_document="commercial_invoice.pdf",
            document_type="commercial_invoice",
            excerpt="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
            used_for_decision=True,
        ),
        EvidenceTableEntry(
            domain="classification",
            fact_key="goods.material_family",
            value="HDPE / polyethylene",
            source_document="inspection_certificate.pdf",
            document_type="inspection_certificate",
            excerpt="Product Hostalen CRP 100 Black HDPE",
            used_for_decision=True,
        ),
        EvidenceTableEntry(
            domain="classification",
            fact_key="goods.density_value",
            value="0.959 g/cm3",
            source_document="inspection_certificate.pdf",
            document_type="inspection_certificate",
            excerpt="Density 0.959 g/cm3",
            used_for_decision=True,
        ),
        EvidenceTableEntry(
            domain="packing",
            fact_key="package.physical_presentation",
            value="935 bags / 17 pallets",
            source_document="packing_list.pdf",
            document_type="packing_list",
            excerpt="935 bags on 17 pallets",
            used_for_decision=True,
        ),
        EvidenceTableEntry(
            domain="classification",
            fact_key="goods.document_hs_code",
            value="39012090",
            source_document="Bill_of_Landing.pdf",
            document_type="bill_of_lading",
            excerpt="HS CODE: 39012090",
            used_for_decision=True,
        ),
        EvidenceTableEntry(
            domain="origin",
            fact_key="country.origin_country",
            value="Germany / DE",
            source_document="certificat_origin.pdf",
            document_type="certificate_of_origin",
            excerpt="Country of origin: Germany",
            used_for_decision=True,
            note="Certificate of origin evidence.",
        ),
        EvidenceTableEntry(
            domain="origin",
            fact_key="origin.legal_function",
            value="A.TR movement/free-circulation evidence, not origin proof",
            source_document="A_TR.pdf",
            document_type="atr_movement_certificate",
            excerpt="A.TR movement certificate",
            used_for_decision=False,
            note="Movement evidence retained separately.",
        ),
        EvidenceTableEntry(
            domain="valuation",
            fact_key="invoice.goods_value",
            value="25,712.50 EUR",
            source_document="commercial_invoice.pdf",
            document_type="commercial_invoice",
            excerpt="Total amount 25,712.50 EUR",
            used_for_decision=True,
        ),
        EvidenceTableEntry(
            domain="valuation",
            fact_key="duty_treatment",
            value="EU-Turkiye customs union (A.TR movement evidence): 0% duty",
            source_document="A_TR.pdf",
            document_type="atr_movement_certificate",
            excerpt="A.TR movement certificate",
            used_for_decision=True,
            note="A.TR is movement/free-circulation evidence, not proof of product origin.",
        ),
    ]
    return BatchLineDecisionSynthesis(
        line_id="decl-line-001",
        product_identity_summary=(
            "Hostalen CRP 100 Black HDPE/polyethylene material, shipped in bags on pallets."
        ),
        classification_decision="approved",
        selected_taric_code="3901209000",
        selected_taric_description="Polyethylene having a specific gravity of 0.94 or more",
        classification_reasoning=(
            "Selected 3901209000. Heading 3901 applies because goods are polymers "
            "of ethylene in primary form. Density about 0.959 g/cm3 supports "
            "subheading 3901.20. 3917211010 rejected because no finished pipe "
            "dimensions/pieces/coils/bundles are evidenced."
        ),
        rejected_alternatives=[
            RejectedAlternativeSynthesis(
                code="3917211010",
                description="Rigid tubes, pipes and hoses of polymers of ethylene",
                reason=(
                    "Rejected: no finished pipe dimensions/pieces/coils/bundles; "
                    "goods are bags/pallets of HDPE material."
                ),
                source="model_primary",
            )
        ],
        origin_summary=(
            "Origin Germany / DE. Certificate of origin is product-origin evidence; "
            "A.TR is movement/free-circulation evidence, not origin proof."
        ),
        valuation_summary=(
            "Customs value 25,712.50 EUR from commercial invoice. DAP Sofia; "
            "no separable post-border deduction evidenced. Duty treatment: "
            "EU-Turkiye customs union (A.TR movement evidence): 0% duty."
        ),
        evidence_table=evidence_table,
        readiness_status="ready",
        reviewer_actions=[],
    )


def _hostalen_synthesis() -> BatchDecisionSynthesis:
    """Return a shipment synthesis wrapping the SET_1-like line."""

    line = _hostalen_line_synthesis()
    return BatchDecisionSynthesis(
        shipment_id="set-1-hostalen",
        created_at=datetime(2026, 6, 17, tzinfo=UTC),
        line_summaries=[line],
        shipment_summary="SET_1 Hostalen HDPE broker decision synthesis.",
        warnings=["DAP Sofia; no separable post-border deduction evidenced."],
        evidence_table=line.evidence_table,
    )


def test_item_detail_panel_renders_set1_classification_decision_synthesis() -> None:
    """Item detail panel should expose the SET_1 evidence trail and rejection."""

    set_lang("en")
    html = to_xml(
        ItemDetailPanel(
            "set-1-hostalen",
            0,
            _hostalen_item(),
            decision_synthesis=_hostalen_line_synthesis(),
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
    assert "a.tr" in lower_html
    assert "not origin proof" in lower_html
    assert "25,712.50 eur" in lower_html
    assert "eu-turkiye customs union" in lower_html
    assert "0% duty" in lower_html


def test_audit_pack_json_embeds_decision_synthesis_evidence_table() -> None:
    """Audit JSON should include selected/rejected codes and evidence table."""

    set_lang("en")
    synthesis = _hostalen_synthesis()
    export = build_batch_audit_pack_export(
        batch=BatchJob(
            job_id="set-1-hostalen",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[_hostalen_item()],
        ),
        decision_synthesis=synthesis,
        generated_at=datetime(2026, 6, 17, tzinfo=UTC),
    )
    payload = json.loads(export.json_text)
    line = payload["decision_synthesis"]["line_summaries"][0]

    assert line["selected_taric_code"] == "3901209000"
    assert line["rejected_alternatives"][0]["code"] == "3917211010"
    assert "no finished pipe dimensions" in line["rejected_alternatives"][0]["reason"].lower()
    assert any(entry["value"] == "0.959 g/cm3" for entry in line["evidence_table"])
    assert any(entry["value"] == "39012090" for entry in line["evidence_table"])
    assert any(
        entry["value"] == "EU-Turkiye customs union (A.TR movement evidence): 0% duty"
        for entry in line["evidence_table"]
    )
    assert "Batch Decision Synthesis" in export.markdown
    assert "Duty treatment: EU-Turkiye customs union (A.TR movement evidence): 0% duty" in export.markdown
