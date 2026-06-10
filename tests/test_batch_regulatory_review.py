"""Tests for batch TARIC regulatory review guards."""

import os
import sys
from types import ModuleType

from fastcore.xml import to_xml
from starlette.testclient import TestClient

os.environ.setdefault("OPENAI_API_KEY", "test-key")
ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_DIR = os.path.join(ROOT_DIR, "src")
sys.path.insert(0, ROOT_DIR)
sys.path.insert(0, SRC_DIR)

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel, _build_review_rows
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
    RegulatoryReviewField,
)
from customs_assistant.core.models import (
    AdditionalCodeRequirement,
    LicenceOrRestrictionRequirement,
    QuotaExposure,
    TaricMeasureRisk,
)


class _FakeBatchProcessor:
    """Minimal batch processor for route-level guard tests."""

    def __init__(self) -> None:
        self.jobs: dict[str, BatchJob] = {}

    def clear_jobs(self) -> None:
        self.jobs.clear()

    def get_job(self, job_id: str) -> BatchJob | None:
        return self.jobs.get(job_id)


def _quota_item() -> ProcessedLineItem:
    return ProcessedLineItem(
        line_number=1,
        description="Frozen beef",
        taric_code="0202301900",
        status=ItemStatus.SUCCESS,
        regulatory_measure_type_ids=[122],
        regulatory_warnings=["Tariff-rate quota (measure type 122)"],
    )


def _structured_risk_item() -> ProcessedLineItem:
    return ProcessedLineItem(
        line_number=4,
        description="Steel fastener",
        taric_code="7318159598",
        status=ItemStatus.SUCCESS,
        measure_risks=[
            TaricMeasureRisk(
                label="Anti-dumping duty",
                measure_type_id=552,
                risk_category="add_cvd",
                additional_code=AdditionalCodeRequirement(required=True),
                review_fields=["manufacturer", "additional_taric_code"],
            ),
            TaricMeasureRisk(
                label="Tariff-rate quota",
                measure_type_id=122,
                risk_category="quota",
                quota=QuotaExposure(
                    exposed=True,
                    order_number="09.1234",
                    licence_required=True,
                ),
                review_fields=["quota_claimed", "proof_or_licence_present"],
            ),
            TaricMeasureRisk(
                label="Import licence",
                measure_type_id=477,
                risk_category="licence",
                licence_or_restriction=LicenceOrRestrictionRequirement(
                    required=True,
                    requirement_type="licence",
                    document_code="L001",
                    blocking=True,
                ),
                review_fields=["proof_or_licence_present", "manual_signoff"],
            ),
        ],
    )


def test_regulatory_review_fields_are_conditional():
    clean_item = ProcessedLineItem(line_number=1, description="Classification only")
    assert clean_item.regulatory_review_fields() == []
    assert clean_item.missing_regulatory_review_fields() == []

    add_item = ProcessedLineItem(
        line_number=2,
        description="Steel fastener",
        regulatory_measure_type_ids=[552],
        regulatory_warnings=[
            "Anti-dumping duty (measure type 552) manufacturer-specific review required"
        ],
    )
    assert add_item.regulatory_review_fields() == [
        RegulatoryReviewField.MANUFACTURER,
        RegulatoryReviewField.ADDITIONAL_TARIC_CODE,
        RegulatoryReviewField.MANUAL_SIGNOFF,
        RegulatoryReviewField.REVIEW_COMMENT,
    ]

    quota_item = _quota_item()
    assert quota_item.regulatory_review_fields() == [
        RegulatoryReviewField.QUOTA_CLAIMED,
        RegulatoryReviewField.MANUAL_SIGNOFF,
        RegulatoryReviewField.REVIEW_COMMENT,
    ]

    licence_item = ProcessedLineItem(
        line_number=3,
        description="Controlled goods",
        regulatory_measure_type_ids=[277],
        regulatory_warnings=["Import prohibition (measure type 277)"],
    )
    assert licence_item.regulatory_review_fields() == [
        RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
        RegulatoryReviewField.MANUAL_SIGNOFF,
        RegulatoryReviewField.REVIEW_COMMENT,
    ]

    structured_item = _structured_risk_item()
    assert structured_item.regulatory_review_fields() == [
        RegulatoryReviewField.MANUFACTURER,
        RegulatoryReviewField.ADDITIONAL_TARIC_CODE,
        RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
        RegulatoryReviewField.QUOTA_CLAIMED,
        RegulatoryReviewField.MANUAL_SIGNOFF,
        RegulatoryReviewField.REVIEW_COMMENT,
    ]


def test_detail_panel_shows_only_required_regulatory_fields():
    clean_html = to_xml(
        ItemDetailPanel(
            "job-clean",
            0,
            ProcessedLineItem(
                line_number=1,
                description="Classification only",
                status=ItemStatus.SUCCESS,
            ),
        )
    )
    assert "Save Review" not in clean_html

    quota_html = to_xml(ItemDetailPanel("job-quota", 0, _quota_item()))
    assert "Quota Claim" in quota_html
    assert "Manual Signoff" in quota_html
    assert "Review Comment" in quota_html
    assert "Manufacturer" not in quota_html
    assert "Additional TARIC Code" not in quota_html

    structured_html = to_xml(ItemDetailPanel("job-structured", 0, _structured_risk_item()))
    assert "ADD/CVD" in structured_html
    assert "Quota order 09.1234" in structured_html
    assert "Document L001" in structured_html
    assert "Manufacturer" in structured_html
    assert "Additional TARIC Code" in structured_html
    assert "Proof/Licence Present" in structured_html


def test_review_rows_guard_approval_checkbox_until_required_fields_are_complete():
    set_lang("en")
    item = _quota_item()
    item.classification_candidate_confirmed = True
    rows = _build_review_rows("job-rows", [item])
    row_html = to_xml(rows[0])

    assert "Review required" in row_html
    assert "disabled" in row_html

    item.regulatory_quota_claimed = False
    item.regulatory_manual_signoff = True
    item.regulatory_review_comment = "Quota not claimed for this line."
    rows = _build_review_rows("job-rows", [item])
    row_html = to_xml(rows[0])

    assert "Regulatory review complete" in row_html
    assert "disabled" not in row_html


def test_approval_endpoint_blocks_until_regulatory_review_complete():
    fake_state = ModuleType("app.state")
    fake_state.assistant = object()
    fake_state.batch_processor = _FakeBatchProcessor()
    previous_main = sys.modules.pop("app.main", None)
    previous_state = sys.modules.get("app.state")
    sys.modules["app.state"] = fake_state

    try:
        from app.main import app, batch_processor

        batch_processor.clear_jobs()
        item = _quota_item()
        item.classification_candidate_confirmed = True
        job = BatchJob(
            job_id="reg-review-guard",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
        batch_processor.jobs[job.job_id] = job

        client = TestClient(app)
        response = client.post(f"/batch/item/{job.job_id}/0/approve")

        assert response.status_code == 200
        assert job.items[0].approved is False
        assert "Approval blocked" in response.text

        save_response = client.post(
            f"/batch/item/{job.job_id}/0/regulatory-review",
            data={
                "regulatory_quota_claimed": "no",
                "regulatory_manual_signoff": "yes",
                "regulatory_review_comment": "Quota not claimed for this line.",
            },
        )
        assert save_response.status_code == 200

        approve_response = client.post(f"/batch/item/{job.job_id}/0/approve")
        assert approve_response.status_code == 200
        assert job.items[0].approved is True
    finally:
        sys.modules.pop("app.main", None)
        if previous_main is not None:
            sys.modules["app.main"] = previous_main
        if previous_state is not None:
            sys.modules["app.state"] = previous_state
        else:
            sys.modules.pop("app.state", None)


def test_side_sheet_override_endpoint_updates_item_and_grid_payload():
    """Manual side-sheet overrides should update the item and patch AG Grid."""

    fake_state = ModuleType("app.state")
    fake_state.assistant = object()
    fake_state.batch_processor = _FakeBatchProcessor()
    previous_main = sys.modules.pop("app.main", None)
    previous_state = sys.modules.get("app.state")
    sys.modules["app.state"] = fake_state

    try:
        from app.main import app, batch_processor

        batch_processor.clear_jobs()
        item = ProcessedLineItem(
            line_number=1,
            description="Ford Fusion 2017 accidented vehicle",
            taric_code="8703249090",
            origin_country="",
            invoice_value=2100.0,
            currency="CAD",
            duty_amount=None,
            status=ItemStatus.SUCCESS,
            classification_confidence="medium",
        )
        job = BatchJob(
            job_id="side-sheet-override",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
        batch_processor.jobs[job.job_id] = job

        client = TestClient(app)
        response = client.post(
            f"/batch/item/{job.job_id}/0/override",
            data={
                "taric_code": "8703809000",
                "invoice_value": "2600.50",
                "duty_amount": "104.02",
                "origin_country": "CA",
                "currency": "CAD",
            },
        )

        assert response.status_code == 200
        assert job.items[0].taric_code == "8703809000"
        assert job.items[0].invoice_value == 2600.5
        assert job.items[0].duty_amount == 104.02
        assert job.items[0].origin_country == "CA"
        assert job.items[0].user_edited is True
        assert job.items[0].classification_candidate_confirmed is True
        assert "window.updateBatchReviewRow" in response.text
        assert "2,600.50 CAD" in response.text
    finally:
        sys.modules.pop("app.main", None)
        if previous_main is not None:
            sys.modules["app.main"] = previous_main
        if previous_state is not None:
            sys.modules["app.state"] = previous_state
        else:
            sys.modules.pop("app.state", None)
