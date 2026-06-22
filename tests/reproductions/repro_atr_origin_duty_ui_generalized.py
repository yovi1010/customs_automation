"""Reproduce generalized A.TR origin, duty, and review UI audit gaps.

Run:
    python -m pytest tests/reproductions/repro_atr_origin_duty_ui_generalized.py
"""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import (
    DocumentEvidencePanel,
    ItemDetailPanel,
    _display_string_list,
)  # noqa: E402
from customs_assistant.batch.decision_pipeline import _apply_duty_treatment_resolution  # noqa: E402
from customs_assistant.batch.document_intelligence import DocumentReconciler  # noqa: E402
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)  # noqa: E402
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR  # noqa: E402
from customs_assistant.batch.models import BatchJob, ProcessedLineItem  # noqa: E402
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance, ValuationResult  # noqa: E402

ATR_TEXT = """
DOLAŞIM BELGESI (MOVEMENT CERTIFICATE)
A.TR
Exporter
ACME EXPORTER
Consignee
EU BUYER
Country of exportation
TÜRKİYE
Country of destination (1)
BULGARIA
INVOICE NUMBER : INV-100
"""


def _provenance(
    source_document: str,
    field_path: str,
    excerpt: str,
) -> EvidenceProvenance:
    """Return synthetic provenance for evidence rendering."""

    return EvidenceProvenance(
        source_document=source_document,
        source_type="synthetic_ocr",
        field_path=field_path,
        excerpt=excerpt,
        page_number=1,
        confidence=0.92,
    )


def _evidence_fact(
    key: str,
    value: object,
    *,
    source_document: str,
    excerpt: str,
) -> EvidenceFact:
    """Return a synthetic origin evidence fact."""

    return EvidenceFact(
        key=key,
        value=value,
        label=key,
        confidence=0.92,
        provenance=[_provenance(source_document, key, excerpt)],
        material=True,
    )


def test_atr_ocr_extracts_dispatch_and_destination_without_footnote_noise() -> None:
    """A.TR field labels should produce countries, not form footnote values."""

    bundle = DocumentReconciler().reconcile_text(
        ATR_TEXT,
        filename="movement_certificate.pdf",
        source_type="ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    dispatch = bundle.declaration_facts.countries.dispatch_country
    destination = bundle.declaration_facts.countries.destination_country

    assert dispatch is not None
    assert dispatch.value == "TÜRKİYE"
    assert destination is not None
    assert destination.value == "BULGARIA"
    assert all(
        str(fact.value) != "(1)"
        for fact in bundle.origin_evidence.invalid_country_codes
    )


def test_atr_document_record_can_drive_zero_duty_and_clear_stale_blockers() -> None:
    """A.TR movement document plus Turkey dispatch should resolve 0% duty."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="line-atr-generalized",
        description="HDPE resin",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=1000,
        missing_information=[
            "agreement_selection",
            "duty_treatment_review",
            "duty_rate_override",
        ],
        duty_treatment_review_required=True,
    )
    result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=Decimal("0"),
        duty_amount=Decimal("0"),
        duty_measure_type_id=106,
        duty_measure_description="Customs Union Duty",
        duty_measure_regulation_id="D0142/96",
    )
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="movement_certificate.pdf",
                document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                role=DocumentRole.SUPPORTING_ORIGIN,
                title="A.TR Movement Certificate",
            )
        ],
        declaration_facts=DeclarationFactBundle(),
    )
    bundle.declaration_facts.countries.dispatch_country = DeclarationFact(
        key="country.dispatch_country",
        category=DeclarationFactCategory.COUNTRY,
        value="Türkiye",
        label="Country of exportation",
        confidence=0.92,
    )

    _apply_duty_treatment_resolution(
        item,
        result,
        job=BatchJob(job_id="atr-generalized", invoice_date=date(2026, 6, 22)),
        bundle=bundle,
    )

    assert item.duty_treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_review_required is False
    assert "duty_treatment_review" not in item.missing_information
    assert "duty_rate_override" not in item.missing_information
    assert "agreement_selection" not in item.missing_information


def test_document_panel_does_not_show_unbacked_eur1_for_another_document() -> None:
    """Document-specific preview must not inherit unrelated shipment proof labels."""

    invoice_filename = "commercial_invoice.pdf"
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename=invoice_filename,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(
                filename="origin_certificate.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
            ),
        ],
        primary_goods_document=invoice_filename,
    )
    bundle.origin_evidence.proof_type = _evidence_fact(
        "origin.proof_type",
        "EUR.1",
        source_document="origin_certificate.pdf",
        excerpt="EUR.1 movement certificate",
    )

    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nGoods value EUR 1000",
            filename=invoice_filename,
            evidence_bundle=bundle,
        )
    )

    assert "EUR.1" not in html


def test_origin_reasoning_is_not_duplicate_of_origin_warning() -> None:
    """The Origin tab should not render the same advisory text twice."""

    set_lang("bg")
    repeated = (
        "Select a preferential agreement, choose A.TR customs union treatment, "
        "or mark no preferential claim. A generic certificate of origin supports "
        "only country of origin; it does not prove preferential origin by itself."
    )
    item = {
        "line_number": 1,
        "description": "HDPE resin",
        "taric_code": "3901209000",
        "origin_country": "DE",
        "proof_of_origin": "certificate_of_origin",
        "origin_reasoning": repeated,
        "origin_evidence": [repeated],
        "origin_flow_status": "requires_more_info",
        "missing_information": ["agreement_selection"],
    }

    html = to_xml(ItemDetailPanel("origin-duplication", 0, item, active_tab="origin"))
    localized = "Изберете митнически режим A.TR за митнически съюз"

    assert html.count(localized) == 1


def test_specific_review_reason_keeps_concrete_conflict_detail() -> None:
    """Review copy should keep concrete conflict details without raw keys."""

    set_lang("en")
    labels = _display_string_list(
        [
            "classification_evidence_conflict: invoice description differs from A.TR goods text",
        ]
    )

    assert any("invoice description differs from A.TR goods text" in label for label in labels)
    assert not any("classification_evidence_conflict" in label for label in labels)
