"""Tests for batch TARIC regulatory review guards."""

import hashlib
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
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
from app.uploads import ValidatedUpload
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    OriginEvidenceAttachment,
    ProcessedLineItem,
    RegulatoryReviewField,
)
from customs_assistant.batch.review_queue import ReviewQueueIssue, build_review_queue_rows
from customs_assistant.core.models import (
    AdditionalCodeRequirement,
    LicenceOrRestrictionRequirement,
    OriginEvidenceBundle,
    OriginEvidenceDraft,
    PendingOriginEvidence,
    QuotaExposure,
    TaricMeasureRisk,
)


class _FakeClassifier:
    """Async fake for batch origin refresh calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, str | None]] = []

    async def refresh_origin_for_item(
        self,
        item: ProcessedLineItem,
        job: BatchJob,
        language: str | None = None,
    ) -> ProcessedLineItem:
        self.calls.append((item.origin_country or "", item.taric_code, language))
        item.origin_flow_status = "review_required"
        item.origin_reasoning = f"Origin refreshed for {item.origin_country or 'missing'}"
        return item


class _FakeValuator:
    """Async fake for batch valuation/TARIC enrichment calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, str | None]] = []

    async def valuate_item(
        self,
        item: ProcessedLineItem,
        job: BatchJob | None = None,
        language: str | None = None,
    ) -> ProcessedLineItem:
        self.calls.append((item.origin_country or "", item.taric_code, language))
        rate = 4.0 if item.origin_country == "CA" else 8.0
        item.customs_value = item.invoice_value
        item.duty_rate = rate
        item.duty_amount = round(float(item.invoice_value or 0.0) * rate / 100, 2)
        item.duty_breakdown = f"Recomputed for origin {item.origin_country}"
        item.status = ItemStatus.SUCCESS
        return item


class _FakeBatchProcessor:
    """Minimal batch processor for route-level guard tests."""

    def __init__(self) -> None:
        self.jobs: dict[str, BatchJob] = {}
        self.classifier = _FakeClassifier()
        self.valuator = _FakeValuator()
        self.saved_jobs: list[str] = []
        self.saved_items: list[tuple[str, int]] = []

    def clear_jobs(self) -> None:
        self.jobs.clear()
        self.classifier.calls.clear()
        self.valuator.calls.clear()
        self.saved_jobs.clear()
        self.saved_items.clear()

    def get_job(self, job_id: str, **_: object) -> BatchJob | None:
        return self.jobs.get(job_id)

    def save_authorized_job(self, job: BatchJob) -> None:
        """Record durable whole-job persistence used by bulk approval."""

        self.jobs[job.job_id] = job
        self.saved_jobs.append(job.job_id)

    def save_authorized_item(self, job: BatchJob, *, item_index: int) -> None:
        """Record durable item-scoped persistence used by single approval."""

        self.jobs[job.job_id] = job
        self.saved_items.append((job.job_id, item_index))


def _restore_app_modules(
    previous_main: ModuleType | None,
    previous_state: ModuleType | None,
) -> None:
    """Restore both module registry and cached package attributes."""

    sys.modules.pop("app.main", None)
    if previous_main is not None:
        sys.modules["app.main"] = previous_main
    if previous_state is not None:
        sys.modules["app.state"] = previous_state
    else:
        sys.modules.pop("app.state", None)

    app_package = sys.modules.get("app")
    if app_package is None:
        return
    if previous_main is not None:
        setattr(app_package, "main", previous_main)
    elif hasattr(app_package, "main"):
        delattr(app_package, "main")
    if previous_state is not None:
        setattr(app_package, "state", previous_state)
    elif hasattr(app_package, "state"):
        delattr(app_package, "state")


@contextmanager
def _app_with_fake_batch_processor() -> Iterator[tuple[object, _FakeBatchProcessor]]:
    """Import app.main with a fake batch processor for route tests."""

    fake_state = ModuleType("app.state")
    fake_state.assistant = object()
    fake_state.batch_processor = _FakeBatchProcessor()
    previous_main = sys.modules.pop("app.main", None)
    previous_state = sys.modules.get("app.state")
    sys.modules["app.state"] = fake_state
    try:
        from app.main import app, batch_processor

        batch_processor.clear_jobs()
        yield app, batch_processor
    finally:
        _restore_app_modules(previous_main, previous_state)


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
    set_lang("en")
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


def test_bulgarian_approval_guard_localizes_required_field_names() -> None:
    """The blocker banner must not leak English field labels in Bulgarian UI."""

    set_lang("bg")
    html = to_xml(ItemDetailPanel("job-bg-labels", 0, _quota_item()))

    assert "Ръчно потвърждение" in html
    assert "Коментар от прегледа" in html
    assert "Manual Signoff" not in html
    assert "Review Comment" not in html


def test_classification_confirmation_action_is_persisted() -> None:
    """The side-sheet confirmation action must durably satisfy its gate."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        item = ProcessedLineItem(
            line_number=1,
            description="Synthetic PVC resin",
            taric_code="3904100080",
            status=ItemStatus.SUCCESS,
            classification_confidence="medium",
            valuation_cascade_review={
                "selected_method_code": "A",
                "selected_method": "Transaction value",
                "blocking_reasons": ["freight_to_eu_border"],
                "incoterm": {"incoterm": "FCA", "review_required": True},
                "additions": [
                    {
                        "key": "transport_to_border",
                        "label": "Transport to EU border",
                        "category": "addition",
                        "article": "UCC Article 71",
                        "amount": 0,
                        "currency": "EUR",
                        "status": "missing",
                        "source": "missing",
                        "source_state": "missing",
                    }
                ],
            },
        )
        job = BatchJob(
            job_id="classification-confirm-action",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
        batch_processor.jobs[job.job_id] = job

        initial_html = to_xml(ItemDetailPanel(job.job_id, 0, item))
        assert f'/batch/item/{job.job_id}/0/review' in initial_html
        assert 'data-classification-confirmation-action="true"' in initial_html

        response = TestClient(app).post(
            f"/batch/item/{job.job_id}/0/review",
        )

        assert response.status_code == 200
        assert item.classification_candidate_confirmed is True
        assert item.status is ItemStatus.REVIEWED
        assert batch_processor.saved_items == [(job.job_id, 0)]
        assert 'data-classification-confirmation-action="true"' not in response.text
        assert 'id="batch-review-row-payloads"' in response.text
        assert 'name="active_tab" value="valuation"' in response.text


def test_freight_override_clears_persisted_valuation_approval_blockers() -> None:
    """An explicit FCA freight value must unlock the valuation approval gate."""

    from app.main import _apply_valuation_adjustment_overrides
    from app.pages.batch.fasthtml_routes import _valuation_review_blocker_labels_from_data

    item = ProcessedLineItem(
        line_number=1,
        description="Synthetic PVC resin",
        taric_code="3904100080",
        origin_country="BE",
        invoice_value=1000.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
        classification_candidate_confirmed=True,
        valuation_review_required_assumptions=["freight_to_eu_border"],
        valuation_cascade_review={
            "selected_method_code": "A",
            "selected_method": "Transaction value",
            "blocking_reasons": [
                "REQUIRES_MORE_INFO: explicit freight_to_eu_border is required.",
                "freight_to_eu_border",
            ],
            "incoterm": {"incoterm": "FCA", "review_required": True},
            "additions": [
                {
                    "key": "transport_to_border",
                    "label": "Transport to EU border",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "amount": 0,
                    "currency": "EUR",
                    "status": "missing",
                    "source": "missing",
                    "source_state": "missing",
                }
            ],
        },
    )

    assert _valuation_review_blocker_labels_from_data(item.model_dump())

    changed = _apply_valuation_adjustment_overrides(
        item,
        {"valuation_addition_transport_to_border": "125.00"},
        reviewer_identity="reviewer-test",
        target_row_index=0,
    )

    assert changed is True
    assert _valuation_review_blocker_labels_from_data(item.model_dump()) == []
    assert item.customs_value == 1125.0
    assert item.valuation_method_used == "A"
    assert item.valuation_review_required_assumptions == []


def test_freight_confirmation_replaces_placeholder_method_and_clears_non_applicable_insurance() -> None:
    """Confirmed FCA inputs must leave a final reviewer-confirmable valuation."""

    from app.main import _apply_valuation_adjustment_overrides

    item = ProcessedLineItem(
        row_index=0,
        line_number=1,
        description="Synthetic goods",
        invoice_value=20250.0,
        customs_value=20250.0,
        currency="EUR",
        valuation_method_used="Requires More Information",
        status=ItemStatus.SUCCESS,
        valuation_review_required_assumptions=[
            "freight_to_eu_border",
            "insurance_cost_missing_no_estimate",
        ],
        valuation_cascade_review={
            "selected_method_code": "A",
            "selected_method": "Transaction value",
            "blocking_reasons": [
                "REQUIRES_MORE_INFO: explicit freight_to_eu_border is required.",
                "insurance_cost_missing_no_estimate",
            ],
            "additions": [
                {
                    "key": "transport_to_border",
                    "label": "Transport to EU border",
                    "category": "addition",
                    "article": "UCC Article 71(1)(e)",
                    "amount": "1250.00",
                    "currency": "EUR",
                    "status": "needs_review",
                    "source": "document",
                    "source_state": "document_extracted",
                },
                {
                    "key": "insurance",
                    "label": "Insurance to EU border",
                    "category": "addition",
                    "article": "UCC Article 71(1)(e)",
                    "amount": "0.00",
                    "currency": "EUR",
                    "status": "not_applicable",
                    "source": "not_applicable",
                    "source_state": "not_applicable",
                },
            ],
        },
    )
    form = {"valuation_addition_transport_to_border": "1250.00"}

    changed = _apply_valuation_adjustment_overrides(
        item,
        form,
        reviewer_identity="reviewer-test",
        target_row_index=0,
    )

    assert changed is True
    assert item.customs_value == 21500.0
    assert item.valuation_method_used == "A"
    assert item.valuation_review_required_assumptions == []
    assert item.valuation_cascade_review is not None
    assert item.valuation_cascade_review.blocking_reasons == []


def test_reconfirming_persisted_freight_clears_stale_valuation_residue() -> None:
    """An unchanged saved freight amount must still reconcile old review markers."""

    from app.main import _apply_valuation_adjustment_overrides

    item = ProcessedLineItem(
        row_index=0,
        line_number=1,
        description="Synthetic goods",
        invoice_value=20250.0,
        customs_value=21500.0,
        currency="EUR",
        valuation_method_used="Requires More Information",
        status=ItemStatus.SUCCESS,
        valuation_review_required_assumptions=["insurance_cost_missing_no_estimate"],
        valuation_cascade_review={
            "selected_method_code": "A",
            "selected_method": "Transaction value",
            "blocking_reasons": [],
            "additions": [
                {
                    "key": "transport_to_border",
                    "label": "Transport to EU border",
                    "category": "addition",
                    "article": "UCC Article 71(1)(e)",
                    "amount": "1250.00",
                    "currency": "EUR",
                    "status": "present",
                    "source": "reviewer_override",
                    "source_state": "reviewer_override",
                },
                {
                    "key": "insurance",
                    "label": "Insurance to EU border",
                    "category": "addition",
                    "article": "UCC Article 71(1)(e)",
                    "amount": "0.00",
                    "currency": "EUR",
                    "status": "not_applicable",
                    "source": "not_applicable",
                    "source_state": "not_applicable",
                },
            ],
        },
    )

    changed = _apply_valuation_adjustment_overrides(
        item,
        {"valuation_addition_transport_to_border": "1250.00"},
        reviewer_identity="reviewer-test",
        target_row_index=0,
    )

    assert changed is True
    assert item.customs_value == 21500.0
    assert item.valuation_method_used == "A"
    assert item.valuation_review_required_assumptions == []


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
        _restore_app_modules(previous_main, previous_state)


def test_approval_endpoint_approves_ready_item_from_valuation_tab() -> None:
    """Detail-panel approval should approve ready items when opened on valuation."""

    set_lang("bg")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        item = ProcessedLineItem(
            line_number=1,
            description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
            taric_code="3901209000",
            origin_country="DE",
            invoice_value=25712.50,
            customs_value=25712.50,
            currency="EUR",
            duty_rate=0.0,
            duty_amount=0.0,
            status=ItemStatus.SUCCESS,
            classification_confidence="high",
            classification_candidate_confirmed=True,
        )
        job = BatchJob(
            job_id="ready-valuation-approve",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).post(
            f"/batch/item/{job.job_id}/0/approve",
            data={"active_tab": "valuation"},
        )

        assert response.status_code == 200
        assert job.items[0].approved is True
        assert job.items[0].status is ItemStatus.SUCCESS
        assert "detail-panel-container" in response.text
        assert "batch-review-row-payloads" in response.text
        assert '"approved": true' in response.text
        assert "review-table-body" in response.text
        assert batch_processor.saved_items == [(job.job_id, 0)]


def test_bulk_approval_endpoint_updates_ag_grid_payloads() -> None:
    """Bulk approval should patch the visible AG Grid rows."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        job = BatchJob(
            job_id="bulk-approve-grid",
            status=JobStatus.COMPLETE,
            total_items=2,
            processed_items=2,
            items=[
                ProcessedLineItem(
                    line_number=1,
                    description="PVC resin",
                    taric_code="3904100090",
                    origin_country="TR",
                    invoice_value=100.0,
                    customs_value=100.0,
                    currency="EUR",
                    status=ItemStatus.SUCCESS,
                    classification_candidate_confirmed=True,
                ),
                ProcessedLineItem(
                    line_number=2,
                    description="Freight line",
                    taric_code="3904100090",
                    origin_country="TR",
                    invoice_value=50.0,
                    customs_value=50.0,
                    currency="EUR",
                    status=ItemStatus.SUCCESS,
                    classification_candidate_confirmed=True,
                ),
            ],
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).post(
            f"/batch/item/{job.job_id}/approve-selected",
            content="approve_idx=0&approve_idx=1",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )

        assert response.status_code == 200
        assert all(item.approved for item in job.items)
        assert "batch-review-row-payloads" in response.text
        assert '"approved": true' in response.text
        assert "review-table-body" not in response.text
        assert batch_processor.saved_jobs == [job.job_id]


def test_side_sheet_override_endpoint_updates_item_and_grid_payload():
    """Manual side-sheet overrides should update the item and patch AG Grid."""

    set_lang("en")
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
            invoice_date=date(2026, 1, 15),
        )
        batch_processor.jobs[job.job_id] = job

        client = TestClient(app)
        response = client.post(
            f"/batch/item/{job.job_id}/0/override",
            data={
                "taric_code": "8703.80.90.00",
                "invoice_value": "2600.50",
                "duty_amount": "104.02",
                "origin_country": "CA",
                "currency": "CAD",
            },
        )

        assert response.status_code == 200
        assert job.items[0].taric_code == "8703809000"
        assert job.items[0].invoice_value == 2600.5
        assert job.items[0].duty_rate == 4.0
        assert job.items[0].duty_amount == 104.02
        assert job.items[0].origin_country == "CA"
        assert [call[:2] for call in batch_processor.classifier.calls] == [("CA", "8703809000")]
        assert [call[:2] for call in batch_processor.valuator.calls] == [("CA", "8703809000")]
        assert job.items[0].origin_override_records
        assert job.items[0].origin_override_records[0].recalculation_status == "completed"
        assert job.items[0].user_edited is True
        assert job.items[0].classification_candidate_confirmed is True
        assert "window.updateBatchReviewRow" in response.text
        assert "2,600.50 CAD" in response.text
    finally:
        _restore_app_modules(previous_main, previous_state)


def test_origin_only_override_recomputes_origin_and_valuation() -> None:
    """Changing only Origin country should recompute stale duty/TARIC outputs."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        item = ProcessedLineItem(
            line_number=1,
            description="Industrial pump",
            taric_code="8413703000",
            origin_country="US",
            invoice_value=1000.0,
            currency="EUR",
            duty_rate=12.0,
            duty_amount=120.0,
            status=ItemStatus.SUCCESS,
            classification_candidate_confirmed=True,
        )
        job = BatchJob(
            job_id="origin-only-recompute",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
            invoice_date=date(2026, 2, 1),
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).post(
            f"/batch/item/{job.job_id}/0/override",
            data={
                "taric_code": "8413703000",
                "invoice_value": "1000.0",
                "duty_amount": "120.0",
                "origin_country": "CA",
                "currency": "EUR",
            },
        )

        assert response.status_code == 200
        assert [call[:2] for call in batch_processor.classifier.calls] == [("CA", "8413703000")]
        assert [call[:2] for call in batch_processor.valuator.calls] == [("CA", "8413703000")]
        assert job.items[0].origin_country == "CA"
        assert job.items[0].duty_rate == 4.0
        assert job.items[0].duty_amount == 40.0
        assert job.items[0].origin_override_records[0].old_value == "US"
        assert job.items[0].origin_override_records[0].new_value == "CA"
        assert job.items[0].origin_override_records[0].recalculation_status == "completed"


def test_duty_rate_override_recalculates_manual_duty_amount() -> None:
    """Manual side-sheet overrides should accept a duty rate when lookup is unresolved."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        item = ProcessedLineItem(
            line_number=1,
            description="PVC INOVYN 267",
            taric_code="3904100015",
            origin_country="BE",
            invoice_value=20700.0,
            customs_value=20700.0,
            currency="EUR",
            duty_rate=None,
            duty_amount=None,
            status=ItemStatus.REQUIRES_INPUT,
            classification_candidate_confirmed=True,
        )
        job = BatchJob(
            job_id="manual-duty-rate",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
            invoice_date=None,
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).post(
            f"/batch/item/{job.job_id}/0/override",
            data={
                "taric_code": "3904100015",
                "invoice_value": "20700.00",
                "duty_rate": "6.5",
                "duty_amount": "",
                "origin_country": "BE",
                "currency": "EUR",
            },
        )

        assert response.status_code == 200
        assert job.items[0].duty_rate == 6.5
        assert job.items[0].duty_amount == 1345.5
        assert job.items[0].duty_rate_override == 6.5
        assert job.items[0].duty_treatment_result is not None
        assert job.items[0].duty_treatment_result.status == "selected"
        assert job.items[0].duty_treatment_result.review_required is False
        assert job.items[0].duty_treatment_result.duty_due_final == Decimal("1345.5")
        assert "duty_rate_override" not in job.items[0].missing_information
        assert batch_processor.valuator.calls == []


def test_apply_all_origin_copies_to_eligible_rows_and_recomputes_each() -> None:
    """Apply-to-all should copy origin only to target rows and recompute per row."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        source = ProcessedLineItem(
            line_number=1,
            description="Source row",
            taric_code="8413703000",
            origin_country="CA",
            invoice_value=1000.0,
            currency="EUR",
            status=ItemStatus.SUCCESS,
        )
        missing_origin = ProcessedLineItem(
            line_number=2,
            description="Missing origin",
            taric_code="8413703000",
            origin_country="",
            invoice_value=2000.0,
            currency="EUR",
            missing_information=["country of origin"],
            status=ItemStatus.SUCCESS,
        )
        missing_proof = ProcessedLineItem(
            line_number=3,
            description="Missing proof",
            taric_code="8413703000",
            origin_country="US",
            invoice_value=3000.0,
            currency="EUR",
            required_documents=["Statement on origin"],
            requires_proof_review=True,
            status=ItemStatus.SUCCESS,
        )
        untouched = ProcessedLineItem(
            line_number=4,
            description="Complete row",
            taric_code="8413703000",
            origin_country="JP",
            invoice_value=4000.0,
            currency="EUR",
            origin_evidence=["Statement on origin detected"],
            status=ItemStatus.SUCCESS,
        )
        job = BatchJob(
            job_id="origin-apply-all",
            status=JobStatus.COMPLETE,
            total_items=4,
            processed_items=4,
            items=[source, missing_origin, missing_proof, untouched],
            invoice_date=date(2026, 2, 1),
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).post(f"/batch/item/{job.job_id}/0/origin/apply-all")

        assert response.status_code == 200
        assert job.items[1].origin_country == "CA"
        assert job.items[2].origin_country == "CA"
        assert job.items[3].origin_country == "JP"
        assert [call[:2] for call in batch_processor.valuator.calls] == [
            ("CA", "8413703000"),
            ("CA", "8413703000"),
        ]
        assert job.items[1].origin_override_records[0].source_row_index == 0
        assert job.items[2].origin_override_records[0].scope == "all_missing_origin"


def test_physical_origin_acknowledgement_clears_missing_proof_queue_issue() -> None:
    """Approving with physical proof acknowledgement creates filing-ready evidence."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        item = ProcessedLineItem(
            line_number=1,
            description="Cotton shirt",
            taric_code="6205200000",
            origin_country="TR",
            required_documents=["Statement on origin"],
            requires_proof_review=True,
            origin_review_required=True,
            missing_information=["proof of origin"],
            status=ItemStatus.SUCCESS,
            classification_candidate_confirmed=True,
            regulatory_proof_or_licence_present=True,
            regulatory_manual_signoff=True,
            regulatory_review_comment="Physical proof documents held by reviewer.",
        )
        job = BatchJob(
            job_id="origin-physical-ack",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).post(
            f"/batch/item/{job.job_id}/0/approve",
            data={"origin_risk_accept": "true", "active_tab": "origin"},
        )

        assert response.status_code == 200
        assert job.items[0].approved is True
        assert job.items[0].origin_proof_acknowledgement is not None
        assert job.items[0].origin_proof_acknowledgement.filing_ready_override is True
        assert "physical" in job.items[0].origin_proof_risk_note.lower()
        queue_row = build_review_queue_rows([job.items[0]])[0]
        assert ReviewQueueIssue.MISSING_ORIGIN_PROOF not in queue_row.issue_keys


def test_origin_evidence_upload_records_metadata_and_detects_conflict(monkeypatch) -> None:
    """Supplemental proof upload should hash metadata and flag origin conflicts."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        main_module = sys.modules["app.main"]
        upload_bytes = b"paper proof bytes"

        def fake_validate_upload(
            filename: str,
            content_bytes: bytes,
            current_session_bytes: int = 0,
        ) -> ValidatedUpload:
            return ValidatedUpload(
                filename=filename,
                content=content_bytes,
                mime_type="application/pdf",
                size_bytes=len(content_bytes),
            )

        async def fake_extract_origin_evidence(
            uploads: list[ValidatedUpload],
        ) -> tuple[PendingOriginEvidence, list[object], str]:
            pending = PendingOriginEvidence(
                draft=OriginEvidenceDraft(
                    filenames=[uploads[0].filename],
                    summary_lines=[
                        "Claimed origin country: CN",
                        "Proof of origin detected: Statement on origin",
                    ],
                    claimed_origin_country="CN",
                    proof_type="Statement on origin",
                    extracted_text_chars=120,
                ),
                evidence=OriginEvidenceBundle(),
                source_text="Claimed origin country: CN",
            )
            return pending, [], pending.source_text

        monkeypatch.setattr(main_module, "validate_upload", fake_validate_upload)
        monkeypatch.setattr(
            main_module,
            "_build_chat_origin_evidence_upload_with_context",
            fake_extract_origin_evidence,
        )
        item = ProcessedLineItem(
            line_number=1,
            description="Origin conflict row",
            taric_code="8413703000",
            origin_country="CA",
            invoice_value=1000.0,
            currency="EUR",
            required_documents=["Statement on origin"],
            requires_proof_review=True,
            status=ItemStatus.SUCCESS,
        )
        job = BatchJob(
            job_id="origin-evidence-conflict",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
            invoice_date=date(2026, 2, 1),
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).post(
            f"/batch/item/{job.job_id}/0/origin-evidence",
            files={"origin_evidence_file": ("proof.pdf", upload_bytes, "application/pdf")},
            data={"scope": "item"},
        )

        assert response.status_code == 200
        attachment = job.items[0].origin_evidence_attachments[0]
        assert attachment.filename == "proof.pdf"
        assert attachment.sha256 == hashlib.sha256(upload_bytes).hexdigest()
        assert attachment.extracted_origin_country == "CN"
        assert attachment.extraction_status == "conflict"
        assert job.items[0].origin_country == "CA"
        assert job.items[0].status == ItemStatus.REQUIRES_INPUT
        assert job.items[0].requires_proof_review is True
        assert "origin evidence country conflict" in job.items[0].missing_information


def test_item_detail_route_preserves_origin_tab_with_latest_evidence() -> None:
    """Reopened side panels should render current job item Origin evidence."""

    set_lang("en")
    with _app_with_fake_batch_processor() as (app, batch_processor):
        item = ProcessedLineItem(
            line_number=1,
            description="HDPE pipe",
            taric_code="3901209000",
            origin_country="DE",
            status=ItemStatus.SUCCESS,
            origin_flow_status="review_required",
            origin_reasoning="Country of origin extracted from certificate evidence.",
            origin_evidence=[
                "Certificate of origin: European Union (Germany) from certificat_origin.pdf",
                "A.TR evidence is movement/free-circulation evidence, not product-origin proof.",
            ],
            origin_citations=[
                "certificat_origin.pdf#pages=1 field=origin.proof_type",
                "atr.pdf#pages=1 field=origin.movement_certificate_type",
            ],
            origin_evidence_attachments=[
                OriginEvidenceAttachment(
                    attachment_id="att-spr-072",
                    filename="certificat_origin.pdf",
                    sha256="b" * 64,
                    mime_type="application/pdf",
                    size_bytes=2048,
                    extraction_status="extracted",
                    extracted_origin_country="DE",
                    proof_type="certificate_of_origin",
                    summary_lines=["Country of Origin: Germany"],
                    applied_to_row_indices=[0],
                )
            ],
        )
        job = BatchJob(
            job_id="spr-072-detail",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
        batch_processor.jobs[job.job_id] = job

        response = TestClient(app).get(f"/batch/item/{job.job_id}/0/detail?active_tab=origin")

        assert response.status_code == 200
        html = response.text
        origin_button = html.split('data-detail-tab="origin"', 1)[1].split("</button>", 1)[0]
        assert "is-active" in origin_button
        assert "certificat_origin.pdf" in html
        assert "certificate_of_origin" in html
        assert "DE" in html
        assert "vibe-origin-proof-card" in html
        assert "movement/free-circulation evidence, not product-origin proof" in html
