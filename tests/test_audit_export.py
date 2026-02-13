import pytest
from customs_assistant.export.audit_trail import AuditTrailExporter
from customs_assistant.core.models import (
    ClassificationResult, ConfidenceLevel, Alternative, 
    LegalContext, BTIDecision, ECJRuling
)

def test_audit_trail_to_markdown():
    # Setup test data
    classification = ClassificationResult(
        taric_code="8211920000",
        taric_code_formatted="8211.92.00.00",
        description="Kitchen knives",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Applied GIR 1 and 6.",
        alternatives=[
            Alternative(code="82119300", description="Other knives", reason_rejected="Not folding.")
        ],
        legal_notes_used=["GIR 1", "GIR 6"]
    )
    
    legal_context = LegalContext(
        bti_decisions=[
            BTIDecision(
                bti_reference="UKBTI123",
                issuing_country="UK",
                nomenclature_code="82119200",
                description_of_goods="Chef knife",
                classification_justification="Typical kitchen knife."
            )
        ],
        ecj_rulings=[
            ECJRuling(
                case_number="C-1/22",
                title="Knives Case",
                summary="Ruling on knives.",
                relevance="Supports classification.",
                url="http://example.com"
            )
        ],
        gir_rules_applied=["GIR 1", "GIR 6"],
        audit_summary="Final audit summary."
    )
    
    # Run exporter
    md_content = AuditTrailExporter.to_markdown(classification, legal_context)
    
    # Verify content
    assert "# Customs Classification Audit Trail" in md_content
    assert "8211920000" in md_content
    assert "Kitchen knives" in md_content
    assert "UKBTI123" in md_content
    assert "C-1/22" in md_content
    assert "Applied GIR 1 and 6." in md_content
    assert "Final audit summary." in md_content
    assert "[View ruling](http://example.com)" in md_content
