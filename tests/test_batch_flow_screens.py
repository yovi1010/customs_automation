"""Unit coverage for the agentic 4-screen batch flow (upload → draft)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fasthtml.common import Div
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.declaration import (
    EDITABLE_XML_PATHS,
    DeclarationFieldView,
    build_declaration_field_views,
    render_declaration_body,
    render_export_modal,
)
from app.pages.batch_flow.diffs import (
    UnknownDocumentCard,
    render_flow_diffs_body,
    render_flow_diffs_page,
)
from app.pages.batch_flow.draft import (
    render_flow_draft_body,
    render_flow_draft_page,
    render_flow_draft_pending,
)
from app.pages.batch_flow.routes import (
    _DRAFT_FREE_TEXT_KEYS,
    _LODGING_XML_PATH,
    _auto_confirm_and_start,
    _draft_body,
    _effective_type_overlays,
    _job_error_is_blocking,
    _localize_job_error,
    _type_overrides,
    _unknown_document_cards,
)
from app.pages.batch_flow.scan import (
    FLOW_SCAN_TYPE_VALUES,
    ScanDocumentRow,
    ScanView,
    aggregate_scan_documents,
    build_scan_view,
    document_type_label,
    merge_filename_type_hints,
    render_flow_scan_page,
    render_scan_list_panel,
    source_filename,
)
from app.pages.batch_flow.ui import FLOW_CSS, flow_busy_overlay, flow_stepper
from app.pages.batch_flow.upload import render_flow_upload_page
from app.routes.batch_flow_resolution import (
    apply_diff_value_pick,
    changed_scan_type_overrides,
)
from app.routes.batch_review_surface import (
    append_packet_review_command,
    approve_packet_after_flow_diffs,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    ComparisonSourceValue,
    ComparisonValueOption,
    PacketComparisonField,
    PacketComparisonMatrix,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.duty_treatment import EU_ORIGIN_NO_IMPORT_DUTY
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def _matrix(*fields: PacketComparisonField) -> PacketComparisonMatrix:
    return PacketComparisonMatrix(
        fields=list(fields),
        match_count=sum(1 for field in fields if field.status is ComparisonFieldStatus.MATCH),
        mismatch_count=sum(
            1 for field in fields if field.status is ComparisonFieldStatus.MISMATCH
        ),
        missing_count=sum(
            1 for field in fields if field.status is ComparisonFieldStatus.MISSING
        ),
    )


def _field(
    field_key: str,
    status: ComparisonFieldStatus,
    *,
    required: bool = True,
    agreed_value: str = "",
    selected_value: str = "",
    sources: list[ComparisonSourceValue] | None = None,
    options: list[ComparisonValueOption] | None = None,
    suggested_option_id: str = "",
) -> PacketComparisonField:
    return PacketComparisonField(
        field_key=field_key,
        label_en=field_key.replace(".", " ").title(),
        label_bg=field_key,
        status=status,
        required=required,
        agreed_value=agreed_value,
        selected_value=selected_value,
        sources=sources or [],
        options=options or [],
        suggested_option_id=suggested_option_id,
    )


def test_upload_screen_is_bulgarian_by_default() -> None:
    """Screen 1 uses the flow stepper and Bulgarian copy."""

    set_lang("bg")
    html = to_xml(render_flow_upload_page([]))

    assert "Документи" in html
    assert "Анализ" in html
    assert "Различия" in html
    assert "Чернова" in html
    assert "Качете документите" in html
    assert "Анализирай пакета" in html
    assert "disabled" in html
    assert "Documents" not in html


def test_upload_screen_enables_analyze_when_primary_is_marked() -> None:
    """The analyze CTA stays gated on an explicit primary invoice."""

    set_lang("en")
    files = [
        {"id": 1, "filename": "invoice.pdf", "is_primary": True, "size_bytes": 2048},
        {"id": 2, "filename": "cmr.pdf", "is_primary": False, "size_bytes": 1024},
    ]
    html = to_xml(render_flow_upload_page(files))

    assert "Analyze the packet" in html
    assert "invoice.pdf" in html
    assert "Primary invoice" in html
    analyze_tag = html.split('hx-post="/batch/flow/analyze"', 1)[1].split(">", 1)[0]
    assert "disabled=" not in analyze_tag
    assert 'hx-indicator="#flow-busy"' in html
    assert 'id="flow-file-input"' in html
    assert "ondrop=" in html
    assert 'hx-post="/batch/flow/file/2/delete"' in html
    assert "hx-delete=" not in html


def test_scan_blocked_invoice_build_explains_how_to_continue() -> None:
    """Invoice-build failure shows a localized next step, not the raw English error."""

    from customs_assistant.batch.models import (
        PacketFinalizationStage,
        PacketFinalizationStatus,
    )

    set_lang("en")
    job = SimpleNamespace(
        job_id="blocked-invoice",
        status=SimpleNamespace(value=JobStatus.BLOCKED_BEFORE_DECISION.value),
        document_bundle=None,
        error="Packet invoice build could not be completed. Review the packet and retry.",
        packet_finalization=SimpleNamespace(
            stage=PacketFinalizationStage.INVOICE_BUILD,
            status=PacketFinalizationStatus.FAILED,
        ),
    )
    view = build_scan_view(
        ocr_files=(("commercial_invoice.pdf", "completed", True),),
        job=job,
        matrix=None,
    )
    html = to_xml(render_flow_scan_page(view))

    assert view.phase == "blocked"
    assert view.block_stage == "invoice_build"
    assert "Packet invoice build could not be completed" not in html
    assert "draft could not be built from the commercial invoice" in html.lower()
    assert "Try analysis again" in html
    assert "Back to documents" in html
    assert 'hx-post="/batch/flow/analyze"' in html


def test_scan_ocr_failure_on_primary_invoice_is_a_hard_stop() -> None:
    """Unreadable primary invoice never proceeds to diffs or draft."""

    set_lang("en")
    view = build_scan_view(
        ocr_files=(
            ("01_invoice.pdf", "failed", True),
            ("02_cmr.pdf", "completed", False),
        ),
        job=None,
        matrix=None,
    )
    html = to_xml(render_flow_scan_page(view))

    assert view.phase == "blocked_ocr"
    assert view.terminal is True
    assert "primary invoice cannot be read" in html.lower()
    assert "Retry OCR" in html


def test_scan_accepts_production_ocr_file_tuples() -> None:
    """Live scan routes pass (file_id, filename, status, is_primary) tuples."""

    set_lang("en")
    view = build_scan_view(
        ocr_files=(
            (135, "01_invoice.pdf", "completed", True),
            (136, "02_cmr.pdf", "running", False),
        ),
        job=None,
        matrix=None,
    )
    html = to_xml(render_flow_scan_page(view))

    assert view.phase == "ocr"
    assert view.documents[0].file_id == 135
    assert view.documents[0].status == "done"
    assert view.documents[1].status == "processing"
    assert "01_invoice.pdf" in html
    assert "OCR and analysis" in html
    assert "/batch/flow/file/135/preview" in html


def test_scan_happy_path_skips_optional_missing_and_opens_draft() -> None:
    """Optional missing fields (insurance) must not force the diffs screen."""

    set_lang("en")
    matrix = _matrix(
        _field("party.seller", ComparisonFieldStatus.MATCH, agreed_value="Seller Ltd."),
        _field("party.buyer", ComparisonFieldStatus.MATCH, agreed_value="Buyer Ltd."),
        _field(
            "valuation.insurance_amount",
            ComparisonFieldStatus.MISSING,
            required=False,
        ),
    )
    job = SimpleNamespace(
        job_id="happy-1",
        status=SimpleNamespace(value=JobStatus.AWAITING_REVIEW.value),
        document_bundle=SimpleNamespace(documents=()),
        error=None,
    )

    view = build_scan_view(
        ocr_files=(("invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
    )

    assert view.phase == "ready_draft"
    assert "To the draft" in to_xml(render_flow_scan_page(view))


def test_scan_logs_classification_restart_without_field_dumps() -> None:
    """A type restart appears as one T0 → T1 line, not field values."""

    set_lang("en")
    provenance = SimpleNamespace(
        source_type="deterministic_type_before_override",
        excerpt="certificate_of_origin",
    )
    job = SimpleNamespace(
        job_id="restart-1",
        status=SimpleNamespace(value=JobStatus.AWAITING_REVIEW.value),
        document_bundle=SimpleNamespace(
            documents=(
                SimpleNamespace(
                    filename="eur1.pdf",
                    parent_filename="",
                    document_type=SimpleNamespace(value="eur1_movement_certificate"),
                    role=SimpleNamespace(value="supporting_origin"),
                    provenance=(provenance,),
                ),
            )
        ),
        error=None,
    )
    matrix = _matrix(
        _field("party.seller", ComparisonFieldStatus.MATCH, agreed_value="Seller Ltd."),
    )

    view = build_scan_view(
        ocr_files=(("eur1.pdf", "completed", False),),
        job=job,
        matrix=matrix,
    )
    html = to_xml(render_flow_scan_page(view))

    assert any("Certificate of origin" in line.text and "→" in line.text for line in view.log_lines)
    assert "eur1.pdf" in html
    assert "ORIGINAL" not in html
    assert "PREPAID" not in html


def test_scan_routes_required_missing_and_mismatches_to_diffs() -> None:
    """Required missing fields and mismatches open the diffs screen."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "package.gross_weight",
            ComparisonFieldStatus.MISMATCH,
            sources=[
                ComparisonSourceValue(
                    source_document="packing.pdf",
                    value_text="25680 kg",
                    excerpt="Gross 25680",
                    suggested=True,
                ),
                ComparisonSourceValue(
                    source_document="cmr.pdf",
                    value_text="25640 kg",
                    excerpt="Gross 25640",
                ),
            ],
        ),
        _field(
            "country.origin_country",
            ComparisonFieldStatus.MISSING,
            required=True,
        ),
        _field(
            "valuation.insurance_amount",
            ComparisonFieldStatus.MISSING,
            required=False,
        ),
    )
    job = SimpleNamespace(
        job_id="diffs-1",
        status=SimpleNamespace(value=JobStatus.AWAITING_REVIEW.value),
        document_bundle=SimpleNamespace(documents=()),
        error=None,
    )

    view = build_scan_view(
        ocr_files=(("invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
        unknown_documents=("scan.pdf",),
    )

    assert view.phase == "ready_diffs"
    html = to_xml(render_flow_scan_page(view))
    assert "To differences" in html
    assert "To the draft" not in html
    assert "/batch/flow/diffs-1/scan/continue" in html
    assert "next screen" not in html.lower()
    assert "flow-scan-summary is-warn" not in html
    assert "packing.pdf: 25680 kg" not in html


def test_scan_collapses_page_segments_to_one_document_row() -> None:
    """Document types are per uploaded file, not per OCR page segment."""

    set_lang("en")
    records = (
        SimpleNamespace(
            filename="Bill_of_Landing.pdf#pages=1",
            parent_filename="Bill_of_Landing.pdf",
            document_type=SimpleNamespace(value="bill_of_lading"),
            role=SimpleNamespace(value="supporting_transport"),
        ),
        SimpleNamespace(
            filename="Bill_of_Landing.pdf#pages=2",
            parent_filename="Bill_of_Landing.pdf",
            document_type=SimpleNamespace(value="commercial_invoice"),
            role=SimpleNamespace(value="supporting"),
        ),
        SimpleNamespace(
            filename="Bill_of_Landing.pdf#pages=3",
            parent_filename="Bill_of_Landing.pdf",
            document_type=SimpleNamespace(value="bill_of_lading"),
            role=SimpleNamespace(value="supporting_transport"),
        ),
        SimpleNamespace(
            filename="commercial_invoice.pdf#pages=1",
            parent_filename="commercial_invoice.pdf",
            document_type=SimpleNamespace(value="commercial_invoice"),
            role=SimpleNamespace(value="primary_goods_invoice"),
        ),
    )
    rows = aggregate_scan_documents(
        records,
        primary_filename="commercial_invoice.pdf",
    )
    names = [row.filename for row in rows]
    assert names == ["Bill_of_Landing.pdf", "commercial_invoice.pdf"]
    bol = next(row for row in rows if row.filename == "Bill_of_Landing.pdf")
    invoice = next(row for row in rows if row.filename == "commercial_invoice.pdf")
    assert bol.type_label == "Bill of lading (B/L)"
    assert bol.badge_label == "Supporting"
    assert invoice.badge_label == "Primary"
    assert source_filename("Bill_of_Landing.pdf#pages=5-6") == "Bill_of_Landing.pdf"

    job = SimpleNamespace(
        job_id="seg-1",
        status=SimpleNamespace(value=JobStatus.AWAITING_REVIEW.value),
        document_bundle=SimpleNamespace(documents=records),
        error=None,
    )
    html = to_xml(
        render_flow_scan_page(
            build_scan_view(
                ocr_files=(
                    ("Bill_of_Landing.pdf", "completed", False),
                    ("commercial_invoice.pdf", "completed", True),
                ),
                job=job,
                matrix=_matrix(
                    _field("party.seller", ComparisonFieldStatus.MATCH, agreed_value="Seller"),
                ),
            )
        )
    )
    assert "Bill_of_Landing.pdf#pages=" not in html
    assert html.count("Bill_of_Landing.pdf") >= 1


def test_scan_groups_uploads_by_source_file_id_not_shared_parent() -> None:
    """A leaked parent filename must not collapse distinct uploads into one row."""

    set_lang("en")
    records = (
        SimpleNamespace(
            filename="commercial_invoice.pdf#pages=1",
            parent_filename="commercial_invoice.pdf",
            source_file_id=142,
            document_id="file-142-pages-1",
            document_type=SimpleNamespace(value="commercial_invoice"),
            role=SimpleNamespace(value="primary_goods_invoice"),
        ),
        SimpleNamespace(
            filename="CMR.pdf#pages=1",
            parent_filename="commercial_invoice.pdf",
            source_file_id=145,
            document_id="file-145-pages-1",
            document_type=SimpleNamespace(value="cmr"),
            role=SimpleNamespace(value="supporting_transport"),
        ),
    )
    rows = aggregate_scan_documents(
        records,
        primary_filename="commercial_invoice.pdf",
    )
    by_id = {row.file_id: row for row in rows}
    assert len(rows) == 2
    assert by_id[142].type_value == "commercial_invoice"
    assert by_id[142].filename == "commercial_invoice.pdf"
    assert by_id[145].type_value == "cmr"
    assert by_id[145].filename == "CMR.pdf"


def test_scan_classified_cmr_select_is_selected_and_enabled() -> None:
    """Classified supporting files keep their type and remain overrideable."""

    set_lang("en")
    records = (
        SimpleNamespace(
            filename="commercial_invoice.pdf#pages=1",
            parent_filename="commercial_invoice.pdf",
            source_file_id=142,
            document_id="file-142-pages-1",
            document_type=SimpleNamespace(value="commercial_invoice"),
            role=SimpleNamespace(value="primary_goods_invoice"),
        ),
        SimpleNamespace(
            filename="CMR.pdf#pages=1",
            parent_filename="CMR.pdf",
            source_file_id=145,
            document_id="file-145-pages-1",
            document_type=SimpleNamespace(value="cmr"),
            role=SimpleNamespace(value="supporting_transport"),
        ),
    )
    job = SimpleNamespace(
        job_id="hostalen-1",
        status=SimpleNamespace(value=JobStatus.AWAITING_REVIEW.value),
        document_bundle=SimpleNamespace(documents=records),
        error=None,
    )
    view = build_scan_view(
        ocr_files=(
            (142, "commercial_invoice.pdf", "completed", True),
            (145, "CMR.pdf", "completed", False),
        ),
        job=job,
        matrix=_matrix(
            _field("party.seller", ComparisonFieldStatus.MATCH, agreed_value="Seller"),
        ),
    )
    html = to_xml(render_flow_scan_page(view))
    cmr = next(row for row in view.documents if row.file_id == 145)
    assert cmr.type_value == "cmr"
    assert cmr.document_id == "file-145-pages-1"
    assert 'value="cmr" selected' in html or 'selected value="cmr"' in html
    assert "/batch/flow/hostalen-1/document/file-145-pages-1/type" in html
    cmr_block = html.split("CMR.pdf", 1)[1].split("</select>", 1)[0]
    assert "disabled" not in cmr_block
    assert 'value="commercial_invoice" selected' not in cmr_block


def test_scan_primary_badge_follows_upload_radio_not_role() -> None:
    """A leaked primary role on another file must not get the Primary badge."""

    set_lang("en")
    records = (
        SimpleNamespace(
            filename="Bill_of_Landing.pdf",
            parent_filename="Bill_of_Landing.pdf",
            document_type=SimpleNamespace(value="bill_of_lading"),
            role=SimpleNamespace(value="primary_goods_invoice"),
        ),
        SimpleNamespace(
            filename="custom_import_inv.pdf",
            parent_filename="custom_import_inv.pdf",
            document_type=SimpleNamespace(value="service_invoice"),
            role=SimpleNamespace(value="primary_goods_invoice"),
        ),
        SimpleNamespace(
            filename="commercial_invoice.pdf",
            parent_filename="commercial_invoice.pdf",
            document_type=SimpleNamespace(value="commercial_invoice"),
            role=SimpleNamespace(value="supporting"),
        ),
    )
    rows = aggregate_scan_documents(
        records,
        primary_filename="commercial_invoice.pdf",
    )
    badges = {row.filename: row.badge_label for row in rows}
    assert badges["commercial_invoice.pdf"] == "Primary"
    assert badges["Bill_of_Landing.pdf"] == "Supporting"
    assert badges["custom_import_inv.pdf"] == "Supporting"


def test_scan_previews_suggested_values_including_mismatches() -> None:
    """Scan shows the primary-ranked suggestion, not the first six MATCH rows."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "party.buyer",
            ComparisonFieldStatus.MISMATCH,
            options=[
                ComparisonValueOption(
                    option_id="party.buyer:buyer-ltd",
                    value_text="Buyer Ltd",
                    source_documents=["commercial_invoice.pdf"],
                    suggested=True,
                ),
                ComparisonValueOption(
                    option_id="party.buyer:placeholder",
                    value_text="(name, adress, country)",
                    source_documents=["cmr.pdf"],
                ),
            ],
            suggested_option_id="party.buyer:buyer-ltd",
        ),
        _field(
            "invoice.total_amount",
            ComparisonFieldStatus.MATCH,
            agreed_value="25712.50 EUR",
        ),
    )
    job = SimpleNamespace(
        job_id="preview-1",
        status=SimpleNamespace(value=JobStatus.AWAITING_REVIEW.value),
        document_bundle=SimpleNamespace(documents=()),
        error=None,
    )
    view = build_scan_view(
        ocr_files=(("commercial_invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
    )
    assert ("Party Buyer", "Buyer Ltd") in view.facts
    assert ("Invoice Total_Amount", "25712.50 EUR") in view.facts
    assert all("adress" not in value.casefold() for _, value in view.facts)


def test_scan_validation_block_with_bundle_opens_diffs() -> None:
    """Reviewable packet issues go to Differences, not a hard stop."""

    from customs_assistant.batch.models import (
        PacketFinalizationStage,
        PacketFinalizationStatus,
    )

    set_lang("en")
    matrix = _matrix(
        _field(
            "package.packages",
            ComparisonFieldStatus.MISMATCH,
            sources=[
                ComparisonSourceValue(
                    source_document="CMR.pdf#pages=1",
                    value_text="935",
                )
            ],
        ),
        _field("party.seller", ComparisonFieldStatus.MISSING, required=True),
    )
    job = SimpleNamespace(
        job_id="val-block",
        status=SimpleNamespace(value=JobStatus.BLOCKED_BEFORE_DECISION.value),
        document_bundle=SimpleNamespace(documents=()),
        error="Packet validation needs reviewer confirmation",
        packet_finalization=SimpleNamespace(
            stage=PacketFinalizationStage.VALIDATION,
            status=PacketFinalizationStatus.FAILED,
        ),
    )
    view = build_scan_view(
        ocr_files=(("invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
    )
    html = to_xml(render_flow_scan_page(view))

    assert view.phase == "ready_diffs"
    assert "To differences" in html
    assert "To the draft" not in html
    assert "needs a review before a draft" not in html.lower()
    assert "CMR.pdf#pages=1: 935" not in html


def test_diffs_screen_renders_conflicts_unknown_docs_and_matched_rows() -> None:
    """Diffs cards expose source quotes, value picks, and the matched list."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "package.gross_weight",
            ComparisonFieldStatus.MISMATCH,
            sources=[
                ComparisonSourceValue(
                    source_document="Packing list",
                    page_range=[1],
                    value_text="25680 kg",
                    excerpt="Gross 25680",
                    suggested=True,
                )
            ],
            options=[
                ComparisonValueOption(
                    option_id="packing",
                    value_text="25680 kg",
                    source_documents=["Packing list"],
                    suggested=True,
                ),
                ComparisonValueOption(
                    option_id="cmr",
                    value_text="25640 kg",
                    source_documents=["CMR"],
                ),
            ],
        ),
        _field(
            "party.buyer",
            ComparisonFieldStatus.MATCH,
            agreed_value="Balkan Polymers AD",
        ),
        _field(
            "valuation.insurance_amount",
            ComparisonFieldStatus.MISSING,
            required=False,
        ),
        _field(
            "country.origin_country",
            ComparisonFieldStatus.MISSING,
            required=True,
        ),
    )
    html = to_xml(
        render_flow_diffs_page(
            "job-9",
            matrix,
            (UnknownDocumentCard(document_id="doc-unk", filename="scan.pdf"),),
        )
    )

    assert "25680 kg" in html
    assert "Use 25680 kg" in html
    assert "scan.pdf" in html
    assert "Leave as undetermined" in html
    assert "Balkan Polymers AD" in html
    assert "was not extracted" in html
    assert "1 missing" in html.lower() or "missing" in html.lower()
    assert "Continue with flagged differences" not in html
    assert "To the draft" in html
    assert "<details" in html.lower()
    assert "Origin is saved for the draft." not in html
    assert 'hx-post="/batch/flow/job-9/diffs/pick"' in html
    assert "country.origin_country" in html
    assert "disabled" in html
    origin_start = html.rfind("<input", 0, html.find('placeholder="TR"'))
    origin_end = html.find(">", html.find('placeholder="TR"')) + 1
    origin_input = html[origin_start:origin_end]
    assert 'id="flow-origin-country"' in origin_input
    assert "flow-diffs-origin-status" in origin_input
    assert "blur" in origin_input
    assert "change, blur" not in origin_input
    assert 'hx-swap="none"' in origin_input
    assert 'hx-target="#flow-diffs-body"' not in origin_input
    assert "hx-preserve" not in origin_input
    assert 'name="origin_country"' in origin_input or "origin_country" in origin_input
    assert "ISO country" in html
    assert 'id="flow-diffs-origin-status"' in html
    assert 'id="flow-diffs-footer"' in html
    assert 'hx-include="#flow-origin-country"' in html


def test_draft_pending_polls_until_decision_items_exist() -> None:
    """Draft waits for classification/origin/valuation without a fake table."""

    set_lang("en")
    html = to_xml(render_flow_draft_pending("job-pending"))

    assert "Preparing the draft" in html
    assert 'hx-get="/batch/flow/job-pending/draft/body"' in html
    assert "flow-pending" in html
    assert "flow-spinner-xl" in html
    assert "is-wide" in html


def test_draft_table_opens_taric_origin_and_value_sheets() -> None:
    """Clickable TARIC, origin, and value cells load the 420px side sheets."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="S-PVC resin grade K-67",
        taric_code="3904100025",
        origin_country="TR",
        customs_value=22975.0,
        currency="EUR",
        quantity=25000,
        unit="kg",
        status=ItemStatus.SUCCESS,
    )
    matrix = _matrix(
        _field("incoterm.code", ComparisonFieldStatus.MATCH, agreed_value="FCA Istanbul"),
        _field("party.seller", ComparisonFieldStatus.MATCH, agreed_value="Anatolia Chemicals"),
        _field("party.buyer", ComparisonFieldStatus.MATCH, agreed_value="Balkan Polymers AD"),
    )
    html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=matrix,
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
        )
    )

    assert "3904" in html
    assert "TR" in html
    assert "is-wide" in html
    assert "/batch/flow/job-draft/sheet/taric/1" in html
    assert "/batch/flow/job-draft/sheet/origin/1" in html
    assert "/batch/flow/job-draft/sheet/value/1" in html
    assert 'hx-post="/batch/flow/job-draft/line/1/override"' in html
    assert '"kind": "duty"' in html
    assert 'placeholder="to be checked"' in html
    assert "Download draft XML" in html
    assert "/batch/flow/job-draft/export/modal" in html


def test_draft_duty_cell_shows_eu_exempted_badge() -> None:
    """Completed TARIC no-measure for EU origin is labeled 0% exempted."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=100.0,
        currency="EUR",
        duty_rate=0.0,
        duty_treatment_basis=EU_ORIGIN_NO_IMPORT_DUTY,
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=_matrix(),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
        )
    )
    assert "0% exempted" in html
    assert 'value="0"' in html


def test_full_declaration_groups_catalog_and_marks_missing_required() -> None:
    """The BG415A view groups the catalog and surfaces missing required fields."""

    set_lang("en")
    catalog = get_bg415a_field_catalog()
    sections = build_declaration_field_views(
        catalog,
        xml_values={"BG415A/Sender": "DEMO"},
        field_sources={},
        reviewer_edited_paths=frozenset(),
    )
    assert sections
    views = [view for _title, group in sections for view in group]
    assert any(view.xml_path == "BG415A/Sender" and view.status == "packet" for view in views)
    missing = [
        DeclarationFieldView(
            xml_path="BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode",
            display_name="Lodging office",
            value="",
            status="missing",
            required=True,
            form_key="lodging_office_code",
        )
    ]
    html = to_xml(render_declaration_body("job-xml", [("flow.decl_section_office", missing)], missing_required=1))
    assert "required fields are still missing" in html.lower()
    assert "Lodging office" in html


def test_xml_export_modal_gates_on_missing_lodging_office() -> None:
    """XML download waits for lodging office, matching the prototype xml path."""

    set_lang("en")
    html = to_xml(
        render_export_modal(
            "job-xml",
            can_download=False,
            missing_labels=("Lodging customs office",),
            has_warnings=False,
            lodging_office_missing=True,
            filename_hint="BG415A_job-xml_draft.xml",
        )
    )

    assert "xml is waiting for 1 field" in html.lower()
    assert "Lodging customs office" in html
    assert "Fill in and download XML" in html


def test_agentic_finalization_form_includes_primary_file_identity() -> None:
    """Auto-confirm reconstructs the OCR panel's document_file_id and OCR text."""

    from app.pages.batch_flow.routes import _agentic_finalization_form

    files = [
        {"id": 11, "filename": "commercial_invoice.pdf", "is_primary": True},
        {"id": 12, "filename": "CMR.pdf", "is_primary": False},
    ]
    appmain = SimpleNamespace(
        _explicit_primary_batch_file=lambda rows: next(
            row for row in rows if row.get("is_primary")
        ),
        _batch_row_id=lambda row: row["id"],
        _batch_row_value=lambda row, key, default="": row.get(key, default),
        _ocr_cache={11: "INVOICE NO 441 / 12.03.2026"},
    )

    form, ocr_text = _agentic_finalization_form(
        appmain,
        files,
        {11: {"field_document_review_confirmed": "true"}},
    )

    assert form["document_file_id"] == "11"
    assert form["document_filename"] == "commercial_invoice.pdf"
    assert ocr_text == "INVOICE NO 441 / 12.03.2026"
    assert "field_review_state_json" in form


def test_resolved_ocr_text_falls_back_to_cache_when_posted_text_is_empty() -> None:
    """Empty agentic ocr_text still uses the OCR cache for the active file."""

    from app.main import _resolved_ocr_text_for_file

    cache = {11: "cached primary", 12: "cached cmr"}

    assert (
        _resolved_ocr_text_for_file(
            11,
            active_file_id=11,
            active_ocr_text="",
            ocr_cache=cache,
        )
        == "cached primary"
    )
    assert (
        _resolved_ocr_text_for_file(
            11,
            active_file_id=11,
            active_ocr_text=" posted override ",
            ocr_cache=cache,
        )
        == " posted override "
    )
    assert (
        _resolved_ocr_text_for_file(
            12,
            active_file_id=11,
            active_ocr_text=" posted override ",
            ocr_cache=cache,
        )
        == "cached cmr"
    )

def test_matched_weight_row_shows_source_document() -> None:
    """Match rows for weights still show which document agreed."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_body(
            "job-weight-match",
            _matrix(
                _field(
                    "package.gross_weight",
                    ComparisonFieldStatus.MATCH,
                    agreed_value="22840 KGS",
                    sources=[
                        ComparisonSourceValue(
                            source_document="packing_list.pdf",
                            value_text="22840 KGS",
                            excerpt="GROSS WEIGHT 22840 KGS",
                        )
                    ],
                )
            ),
        )
    )

    assert "22840 KGS" in html
    assert "From packing_list.pdf" in html
    assert "Match" in html


def test_diffs_missing_cards_use_field_specific_copy() -> None:
    """Missing invoice value and weights must not share one customs-value note."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_body(
            "job-missing",
            _matrix(
                _field(
                    "invoice.total_amount",
                    ComparisonFieldStatus.MISSING,
                    required=True,
                ),
                _field(
                    "package.gross_weight",
                    ComparisonFieldStatus.MISSING,
                    required=True,
                ),
                _field(
                    "package.net_weight",
                    ComparisonFieldStatus.MISSING,
                    required=True,
                ),
            ),
        )
    )

    assert "invoice goods value plus freight" in html
    assert "packing list or CMR" in html
    assert "Net weight is usually on the packing list" in html


def test_diffs_origin_missing_card_does_not_claim_packet_absence() -> None:
    """Origin missing copy must not say the packet has no country of origin."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_body(
            "job-origin-missing",
            _matrix(
                _field(
                    "country.origin_country",
                    ComparisonFieldStatus.MISSING,
                    required=True,
                ),
            ),
        )
    )

    assert "was not extracted" in html
    assert "found in the packet" not in html
    assert "certificate of origin may already be in the packet" not in html
    assert "OCR did not read" not in html
    assert "ISO country" in html
    assert "Confirm the document type" not in html


def test_diffs_singleton_mismatch_uses_confirm_copy() -> None:
    """A one-option weight card must not say documents disagree."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_page(
            "job-confirm",
            _matrix(
                _field(
                    "package.net_weight",
                    ComparisonFieldStatus.MISMATCH,
                    sources=[
                        ComparisonSourceValue(
                            source_document="packing_list.pdf",
                            page_range=[1],
                            value_text="23.375,00 KGS",
                            excerpt="23.375,00KGS",
                            suggested=True,
                        )
                    ],
                    options=[
                        ComparisonValueOption(
                            option_id="package.net_weight:23375",
                            value_text="23.375,00 KGS",
                            source_documents=["packing_list.pdf"],
                            suggested=True,
                        )
                    ],
                    suggested_option_id="package.net_weight:23375",
                ),
            ),
        )
    )

    assert "Confirm: Package Net Weight" in html or "Confirm:" in html
    assert "Documents disagree" not in html
    assert "Only one value was extracted" in html
    assert "Use 23.375,00 KGS" in html


def test_scan_inspection_certificate_is_a_dropdown_type() -> None:
    """Inspection certificates must be selectable instead of falling through to invoice."""

    set_lang("en")
    assert "inspection_certificate" in FLOW_SCAN_TYPE_VALUES
    assert document_type_label("inspection_certificate") == "Inspection certificate"


def test_auto_confirm_posts_primary_document_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scan auto-start must send the legacy identity fields reconciliation needs."""

    import app.main as app_main

    files = [
        {"id": 12, "filename": "cmr.pdf", "is_primary": False},
        {"id": 11, "filename": "commercial_invoice.pdf", "is_primary": True},
    ]
    launched: list[object] = []
    completed = app_main.OcrExecutionStatus.COMPLETED
    monkeypatch.setattr(
        app_main,
        "_ocr_execution_state",
        {
            11: SimpleNamespace(status=completed),
            12: SimpleNamespace(status=completed),
        },
    )
    monkeypatch.setattr(app_main, "_ocr_cache", {11: "INVOICE OCR", 12: "CMR OCR"})
    monkeypatch.setattr(app_main, "_stored_review_state", lambda _files: {})
    monkeypatch.setattr(app_main, "_persist_review_state", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(
        app_main.batch_processor,
        "reserve_job",
        lambda **_kwargs: SimpleNamespace(job_id="job-agentic", created=True),
    )
    monkeypatch.setattr(app_main, "_launch_confirmed_batch_finalization", launched.append)
    monkeypatch.setattr(app_main, "_retention_epoch_by_job", {})

    job_id = _auto_confirm_and_start(app_main, {"session_id": "sess-1"}, files)

    assert job_id == "job-agentic"
    assert len(launched) == 1
    request = launched[0]
    assert request.form["document_file_id"] == "11"
    assert request.form["document_filename"] == "commercial_invoice.pdf"
    assert request.ocr_text == "INVOICE OCR"


def test_diffs_error_banner_keeps_body_wrapper() -> None:
    """Pick failures must stay inside #flow-diffs-body so HTMX does not wipe the screen."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_body(
            "job-1",
            _matrix(),
            error_message="The reviewed packet snapshot is not available yet.",
        )
    )

    assert 'id="flow-diffs-body"' in html
    assert "The reviewed packet snapshot is not available yet." in html


def test_diffs_get_initializes_snapshot_and_pick_keeps_body(monkeypatch) -> None:
    """A blocked job without a ledger can still pick values without wiping diffs."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    set_lang("en")
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-diffs-snap-1",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
        error=(
            "Packet validation needs reviewer confirmation before customs "
            "decisions can start."
        ),
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        pick = client.post(
            f"/batch/flow/{job.job_id}/diffs/pick",
            data={"field_key": "party.seller", "value": "Synthetic Seller GmbH"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )

    assert pick.status_code == 200
    assert 'id="flow-diffs-body"' in pick.text
    assert "Reviewed packet snapshot is not available." not in pick.text
    assert stored is not None
    assert stored.packet_snapshot_ledger is not None
    assert stored.packet_snapshot_ledger.snapshots


def test_draft_banners_and_lodging_warn_when_office_empty() -> None:
    """Happy-path, resolved, flagged, and lodging-empty banners are distinct."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Resin",
        taric_code="3904100025",
        origin_country="TR",
        customs_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    matrix = _matrix(
        _field("party.seller", ComparisonFieldStatus.MATCH, agreed_value="Seller")
    )
    empty_office = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=matrix,
            worksheet=None,
            flagged=False,
            lodging_office="",
        )
    )
    assert "lodging customs office is missing" in empty_office.lower()
    assert "is-blocking" in empty_office
    resolved = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=matrix,
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
            diffs_seen=True,
        )
    )
    assert "Differences were applied" in resolved
    assert "/batch/flow/job-draft/diffs" in resolved
    flagged = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=matrix,
            worksheet=None,
            flagged=True,
            lodging_office="BG003240",
            diffs_seen=True,
        )
    )
    assert "flagged differences" in flagged.lower()


def test_draft_page_skip_diffs_and_export_ready_modal() -> None:
    """Happy-path draft chrome and the ready export modal match v3."""

    set_lang("en")
    page = to_xml(
        render_flow_draft_page("job-draft", Div("body"), skip_diffs=True)
    )
    assert "is-skip" in page
    ready = to_xml(
        render_export_modal(
            "job-xml",
            can_download=True,
            missing_labels=(),
            has_warnings=True,
            lodging_office_missing=False,
            filename_hint="BG415A_job-xml_draft.xml",
        )
    )
    assert "Cancel" in ready
    assert "/batch/export/job-xml/excel" in ready
    assert "Download draft XML" in ready


def test_draft_pending_surfaces_resume_error() -> None:
    """A parked decision gate shows a localized stop, not a spinning poll."""

    set_lang("en")
    html = to_xml(
        render_flow_draft_pending(
            "job-pending",
            error_message="Resolve the highlighted packet inconsistency before classification.",
            blocked=True,
        )
    )

    assert "Resolve the highlighted packet inconsistency before classification." in html
    assert 'hx-get="/batch/flow/job-pending/draft/body"' not in html
    assert "flow-spinner" not in html
    assert "Back to differences" in html


def test_flow_review_commands_append_without_mutating_the_bundle() -> None:
    """Type overlay, header CORRECT_FACT, and goods edits stay on the command log."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    from customs_assistant.batch.document_intelligence.models import (
        DocumentRole,
        DocumentType,
    )

    unknown = bundle.documents[-1].model_copy(
        update={
            "document_type": DocumentType.UNKNOWN,
            "role": DocumentRole.UNKNOWN,
            "filename": "mystery_scan.pdf",
        }
    )
    documents = list(bundle.documents)
    documents[-1] = unknown
    bundle = bundle.model_copy(update={"documents": documents})
    original_type = unknown.document_type
    ledger, command_log = initialize_packet_review_state(
        packet_id="flow-cmd-1",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="flow-cmd-1",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    assert len(_unknown_document_cards(job)) == 1

    appended = append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.RECLASSIFY_DOCUMENT,
        target_id=unknown.document_id,
        reason="flow_scan_type_override",
        field_key="document.type",
        after_value="cmr",
        idempotency_key=f"flow_doc_type:{unknown.document_id}:cmr",
    )
    assert appended is True
    assert job.document_bundle is not None
    assert job.document_bundle.documents[-1].document_type is original_type
    assert _type_overrides(job)[unknown.document_id] == "cmr"
    assert _unknown_document_cards(job) == ()

    appended_fact = append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=job.packet_review_command_log.revision,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="flow.procedure",
        field_key="flow.procedure",
        after_value="IM 40 + 000",
        reason="flow_draft_field_correction",
        idempotency_key="flow_draft_field:flow.procedure:test",
    )
    assert appended_fact is True
    snapshot = job.packet_snapshot_ledger.current_snapshot
    assert snapshot.reviewed_values["flow.procedure"] == "IM 40 + 000"

    picked = apply_diff_value_pick(
        job,
        field_key="incoterm.code",
        value="FCA Istanbul",
        actor_id="reviewer-1",
        reason="flow_draft_field_correction",
    )
    assert picked is True
    assert job.packet_review_command_log.commands[-1].command_type is (
        ReviewCommandType.CORRECT_FACT
    )

    line_id = job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].line_id
    appended_row = append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=job.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=line_id,
        reason="flow_draft_goods_edit",
        description="Corrected HDPE resin",
        quantity="1000",
        unit="kg",
        idempotency_key=f"flow_goods:{line_id}:description:test",
    )
    assert appended_row is True
    assert job.packet_review_command_log.commands[-1].command_type is (
        ReviewCommandType.EDIT_GOODS_ROW
    )
    row = next(
        item
        for item in job.packet_snapshot_ledger.current_snapshot.reviewed_rows
        if item.line_id == line_id
    )
    assert row.description == "Corrected HDPE resin"


def test_happy_path_draft_stepper_marks_diffs_skipped() -> None:
    """A no-issue draft keeps step 3 visible but muted."""

    set_lang("en")
    html = to_xml(flow_stepper("draft", skip_diffs=True))
    assert "is-skip" in html
    assert "none" in html
    set_lang("bg")
    assert "няма" in to_xml(flow_stepper("draft", skip_diffs=True))


def test_lodging_stays_on_the_declaration_field_store() -> None:
    """Draft lodging edits reuse the BG415A office path, not a second store."""

    assert _LODGING_XML_PATH in EDITABLE_XML_PATHS
    assert _DRAFT_FREE_TEXT_KEYS == frozenset(
        {"flow.procedure", "flow.invoice_ref", "flow.declarant"}
    )


def test_upload_compact_add_files_primary_row_and_analyze_indicator() -> None:
    """After the first file the drop zone collapses and Analyze shows the overlay."""

    set_lang("en")
    html = to_xml(
        render_flow_upload_page(
            [
                {
                    "id": 1,
                    "filename": "invoice.pdf",
                    "is_primary": True,
                    "size_bytes": 2048,
                }
            ]
        )
    )

    assert "Add files" in html
    assert "is-compact" in html
    assert "is-primary" in html
    assert 'hx-indicator="#flow-busy"' in html
    assert 'id="flow-busy"' in html
    assert "flowAssignDroppedFiles" in html


def test_scan_in_progress_shows_progress_and_done_uses_click_preview() -> None:
    """Waiting scan uses skeletons; classified scan uses click Preview and one CTA."""

    set_lang("en")
    waiting = ScanView(
        phase="ocr",
        job_id="scan-wait",
        documents=(
            ScanDocumentRow(
                filename="invoice.pdf",
                file_id=1,
                status="pending",
                type_value="commercial_invoice",
                type_label="Commercial invoice",
            ),
        ),
        done_count=0,
        total_count=1,
    )
    waiting_html = to_xml(render_flow_scan_page(waiting))
    assert "The agent is reading the packet" in waiting_html
    assert "0 / 1" in waiting_html
    assert "flow-progress" in waiting_html
    assert "flow-skel" in waiting_html
    assert "To differences" in waiting_html
    assert "disabled" in waiting_html
    assert 'id="flow-busy"' in waiting_html

    done = ScanView(
        phase="ready_diffs",
        job_id="scan-done",
        documents=(
            ScanDocumentRow(
                filename="invoice.pdf",
                file_id=1,
                status="done",
                type_value="commercial_invoice",
                type_label="Commercial invoice",
            ),
        ),
        done_count=1,
        total_count=1,
        diff_count=1,
        missing_count=0,
        match_count=2,
    )
    done_html = to_xml(render_flow_scan_page(done))
    assert "Documents classified" in done_html
    assert "Preview" in done_html
    assert "dblclick" not in done_html
    assert 'hx-trigger="click, keyup[key==\'Enter\']"' in done_html or "hx-trigger=\"click" in done_html
    assert "To differences" in done_html
    assert "To the draft" not in done_html
    assert "To extracted-data analysis" not in done_html


def test_diffs_footer_has_two_actions_and_collapsed_matches() -> None:
    """Diffs keeps Back + To draft only, with matches behind details."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "package.gross_weight",
            ComparisonFieldStatus.MISMATCH,
            selected_value="25680 kg",
            sources=[
                ComparisonSourceValue(
                    source_document="Packing list",
                    page_range=[1],
                    value_text="25680 kg",
                    excerpt="Gross 25680",
                    suggested=True,
                )
            ],
            options=[
                ComparisonValueOption(
                    option_id="packing",
                    value_text="25680 kg",
                    source_documents=["Packing list"],
                    suggested=True,
                )
            ],
        ),
        _field(
            "party.buyer",
            ComparisonFieldStatus.MATCH,
            agreed_value="Balkan Polymers AD",
        ),
    )
    html = to_xml(render_flow_diffs_page("job-9", matrix))
    assert "<details" in html.lower()
    assert "Matching" in html
    assert html.count('class="flow-btn flow-btn-primary"') == 1
    assert html.count('class="flow-btn flow-btn-secondary"') == 1
    assert "Continue with flagged differences" not in html
    assert 'id="flow-busy"' in html


def test_xml_export_modal_hides_schema_labels_under_technical_details() -> None:
    """Office field stays visible; English schema strings sit in a collapsed block."""

    set_lang("en")
    html = to_xml(
        render_export_modal(
            "job-xml",
            can_download=False,
            missing_labels=("Lodging customs office", "Sender code"),
            has_warnings=False,
            lodging_office_missing=True,
            filename_hint="BG415A_job-xml_draft.xml",
        )
    )

    assert "xml is waiting for 1 field" in html.lower()
    assert "Lodging customs office" in html
    assert "Technical details" in html
    assert "<details" in html.lower()
    assert "Sender code" in html
    assert "Fill in and download XML" in html
    assert "flow-link" in html
    assert "flow-btn-secondary" not in html.split("Open the full declaration")[0][-80:]


def test_flow_roots_mount_busy_overlay() -> None:
    """Upload, scan, diffs, and draft shells share the same overlay target."""

    set_lang("en")
    upload = to_xml(render_flow_upload_page([]))
    scan = to_xml(
        render_flow_scan_page(ScanView(phase="ocr", job_id="j1", total_count=1))
    )
    diffs = to_xml(render_flow_diffs_page("j1", _matrix()))
    draft = to_xml(render_flow_draft_page("j1", Div("body")))
    for html in (upload, scan, diffs, draft):
        assert 'id="flow-busy"' in html
        assert 'id="flow-root"' in html


_PACKET_INCONSISTENCY_ERROR = (
    "Resolve the highlighted packet inconsistency before classification."
)


def test_draft_origin_cell_overlays_reviewed_matrix_origin() -> None:
    """A placeholder origin on the line item yields to the Diffs pick."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Resin",
        taric_code="3904100025",
        origin_country="=",
        customs_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=_matrix(
                _field(
                    "country.origin_country",
                    ComparisonFieldStatus.MATCH,
                    agreed_value="TR",
                    selected_value="TR",
                )
            ),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
            reviewed_values={"country.origin_country": "TR"},
        )
    )
    origin_at = html.index('hx-get="/batch/flow/job-draft/sheet/origin/1"')
    origin_cell = html[origin_at : origin_at + 140]
    assert ">TR<" in origin_cell or ">TR</" in origin_cell
    assert ">=" not in origin_cell


def test_blocked_draft_pending_is_localized_without_poll() -> None:
    """Gated classification shows localized copy and does not keep polling."""

    assert _job_error_is_blocking(_PACKET_INCONSISTENCY_ERROR)
    set_lang("en")
    en_html = to_xml(
        render_flow_draft_pending(
            "job-pending",
            error_message=_localize_job_error(_PACKET_INCONSISTENCY_ERROR),
            blocked=True,
        )
    )
    assert "highlighted packet inconsistency" in en_html
    assert "flow-spinner" not in en_html
    assert 'hx-get="/batch/flow/job-pending/draft/body"' not in en_html

    set_lang("bg")
    bg_html = to_xml(
        render_flow_draft_pending(
            "job-pending",
            error_message=_localize_job_error(_PACKET_INCONSISTENCY_ERROR),
            blocked=True,
        )
    )
    assert "Resolve the highlighted packet inconsistency" not in bg_html
    assert "несъответствие" in bg_html
    assert "flow-spinner" not in bg_html
    assert 'hx-get="/batch/flow/job-pending/draft/body"' not in bg_html


def test_scan_finalizing_uses_extracting_copy() -> None:
    """After OCR is complete the scan panel talks about facts, not reading."""

    set_lang("en")
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="finalizing",
                job_id="scan-fin",
                documents=(
                    ScanDocumentRow(
                        filename="invoice.pdf",
                        file_id=1,
                        status="done",
                        type_value="commercial_invoice",
                        type_label="Commercial invoice",
                    ),
                ),
                done_count=8,
                total_count=8,
            )
        )
    )
    assert "Extracting facts and reconciling documents" in html
    assert "The agent is working. You can watch each step." not in html


def test_diffs_option_notes_are_localized() -> None:
    """Known English comparison notes render in the UI language."""

    matrix = _matrix(
        _field(
            "package.gross_weight",
            ComparisonFieldStatus.MISMATCH,
            sources=[
                ComparisonSourceValue(
                    source_document="Invoice",
                    page_range=[1],
                    value_text="100 kg",
                    suggested=True,
                )
            ],
            options=[
                ComparisonValueOption(
                    option_id="invoice",
                    value_text="100 kg",
                    source_documents=["Invoice"],
                    suggested=True,
                    note="Supported by the primary invoice.",
                ),
                ComparisonValueOption(
                    option_id="cmr",
                    value_text="120 kg",
                    source_documents=["CMR"],
                    note="Supported by 2 documents.",
                ),
            ],
        )
    )
    set_lang("bg")
    html = to_xml(render_flow_diffs_page("job-9", matrix))
    assert "Supported by the primary invoice." not in html
    assert "Supported by 2 documents." not in html
    assert "Подкрепено от основната фактура." in html
    assert "Подкрепено от 2 документа." in html


def test_busy_overlay_does_not_enable_pico_aria_busy_spinner() -> None:
    """Pico's [aria-busy] ::before is the extra dark spinner on Analyze."""

    html = to_xml(flow_busy_overlay())
    assert 'aria-busy="true"' not in html
    from app.pages.batch_flow.ui import FLOW_CSS

    assert ".flow-busy::before" in FLOW_CSS
    assert "content: none" in FLOW_CSS


def test_scan_filename_hints_avoid_default_invoice_dropdown() -> None:
    """Named uploads show their hinted type as soon as OCR finishes."""

    set_lang("en")
    view = build_scan_view(
        ocr_files=(
            (1, "commercial_invoice.pdf", "completed", True),
            (2, "CMR.pdf", "completed", False),
            (3, "packing_list.pdf", "completed", False),
            (4, "scan-unknown.pdf", "completed", False),
            (5, "certificat_origin.pdf", "completed", False),
        ),
        job=None,
        matrix=None,
    )
    by_name = {row.filename: row for row in view.documents}
    assert by_name["CMR.pdf"].type_value == "cmr"
    assert by_name["packing_list.pdf"].type_value == "packing_list"
    assert by_name["commercial_invoice.pdf"].type_value == "commercial_invoice"
    assert by_name["certificat_origin.pdf"].type_value == "certificate_of_origin"
    assert by_name["scan-unknown.pdf"].type_value == ""
    html = to_xml(render_flow_scan_page(view))
    cmr_block = html.split("CMR.pdf", 1)[1].split("packing_list.pdf", 1)[0]
    assert "flow-type-select" in cmr_block
    assert 'value="cmr" selected' in cmr_block or 'selected value="cmr"' in cmr_block
    unknown_block = html.split("scan-unknown.pdf", 1)[1]
    assert "flow-type-select" not in unknown_block.split("</div>", 2)[0] or "OCR and analysis" in unknown_block
    assert "OCR and analysis" in unknown_block


def test_scan_type_select_waits_for_classification() -> None:
    """OCR-complete rows must not default the dropdown to commercial invoice."""

    set_lang("en")
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="ocr",
                job_id="scan-types",
                documents=(
                    ScanDocumentRow(
                        filename="CMR.pdf",
                        file_id=1,
                        status="done",
                    ),
                    ScanDocumentRow(
                        filename="packing_list.pdf",
                        file_id=2,
                        document_id="doc-pack",
                        status="done",
                        type_value="packing_list",
                        type_label="Packing list",
                    ),
                ),
                done_count=2,
                total_count=2,
            )
        )
    )
    cmr_block = html.split("CMR.pdf", 1)[1].split("packing_list.pdf", 1)[0]
    assert "flow-type-select" not in cmr_block
    assert "OCR and analysis" in cmr_block
    packing_block = html.split("packing_list.pdf", 1)[1]
    assert "flow-type-select" in packing_block
    packing_select = packing_block.split("<select", 1)[1].split("</select>", 1)[0]
    assert 'value="packing_list" selected' in packing_select or 'selected value="packing_list"' in packing_select
    assert 'value="commercial_invoice" selected' not in packing_select

    set_lang("bg")
    bg_html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="ocr",
                documents=(
                    ScanDocumentRow(
                        filename="CMR.pdf",
                        file_id=1,
                        status="done",
                    ),
                ),
                done_count=1,
                total_count=1,
            )
        )
    )
    assert "Търговска фактура" not in bg_html
    assert "OCR и анализ" in bg_html


def test_type_select_uses_one_custom_chevron_and_scan_does_not_stretch() -> None:
    """Native + Pico chevrons stacked; Scan used to fill leftover viewport."""

    assert "appearance: none" in FLOW_CSS
    assert "appearance: auto" not in FLOW_CSS
    assert FLOW_CSS.count("background-image: url(") == 1
    assert "padding-inline-end: 22px !important" in FLOW_CSS
    assert ".flow-footer-bar { position: static;" in FLOW_CSS
    assert "main:has(#flow-root)" in FLOW_CSS
    assert "min-height: 0 !important" in FLOW_CSS


def test_unknown_certificate_of_origin_filename_is_not_left_undefined() -> None:
    """Thin OCR + 'do not classify by filename' must not wipe certificat_origin.pdf."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    from customs_assistant.batch.document_intelligence.models import (
        DocumentRole,
        DocumentType,
    )

    unknown = bundle.documents[-1].model_copy(
        update={
            "document_type": DocumentType.UNKNOWN,
            "role": DocumentRole.UNKNOWN,
            "filename": "certificat_origin.pdf",
        }
    )
    documents = list(bundle.documents)
    documents[-1] = unknown
    bundle = bundle.model_copy(update={"documents": documents})
    ledger, command_log = initialize_packet_review_state(
        packet_id="flow-coo-1",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="flow-coo-1",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    overlays = merge_filename_type_hints(bundle, {})
    assert overlays[unknown.document_id] == "certificate_of_origin"
    assert _unknown_document_cards(job) == ()

    set_lang("en")
    view = build_scan_view(
        ocr_files=((1, "certificat_origin.pdf", "completed", False),),
        job=job,
        matrix=None,
        unknown_documents=tuple(card.filename for card in _unknown_document_cards(job)),
        type_overrides=overlays,
    )
    row = next(
        item
        for item in view.documents
        if source_filename(item.filename) == "certificat_origin.pdf"
    )
    assert row.type_value == "certificate_of_origin"
    assert row.is_unknown is False
    html = to_xml(render_flow_scan_page(view))
    select = html.split("certificat_origin.pdf", 1)[1].split("</select>", 1)[0]
    assert (
        'value="certificate_of_origin" selected' in select
        or 'selected value="certificate_of_origin"' in select
    )
    assert 'value="unknown" selected' not in select
    assert _type_overrides(job) == {}
    assert changed_scan_type_overrides(bundle, _type_overrides(job)) == {}
    hinted = _effective_type_overlays(job)
    assert hinted[unknown.document_id] == "certificate_of_origin"
    assert changed_scan_type_overrides(bundle, hinted) == {
        unknown.document_id: "certificate_of_origin"
    }


def test_reextracting_scan_keeps_classified_copy() -> None:
    """Type re-extract must not flash the earlier 'agent is reading' screen."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "country.origin_country",
            ComparisonFieldStatus.MISSING,
            required=True,
        ),
    )
    job = SimpleNamespace(
        job_id="reextract-keep-ui",
        status=SimpleNamespace(value=JobStatus.BLOCKED_BEFORE_DECISION.value),
        document_bundle=SimpleNamespace(documents=()),
        error=None,
    )
    view = build_scan_view(
        ocr_files=((1, "invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
        reextracting=True,
    )
    assert view.phase == "ready_diffs"
    assert view.reextracting is True
    assert view.terminal is False
    html = to_xml(render_scan_list_panel(view))
    assert "Documents classified" in html
    assert "The agent is reading the packet" not in html
    assert "Extracting facts and reconciling documents" not in html
    assert 'hx-get="/batch/flow/scan/list"' in html
    continue_btn = html.split("To differences", 1)[0]
    continue_btn = continue_btn[continue_btn.rfind("<button") :]
    assert " disabled" in continue_btn or 'disabled="True"' in continue_btn


def test_diffs_to_draft_waits_for_required_origin() -> None:
    """Picking conflicts is not enough while country of origin is still blank."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "package.net_weight",
            ComparisonFieldStatus.MISMATCH,
            selected_value="24750.0000 KGS",
        ),
        _field(
            "country.origin_country",
            ComparisonFieldStatus.MISSING,
            required=True,
        ),
    )
    html = to_xml(render_flow_diffs_page("job-origin", matrix))
    waiting_button = html.split("To the draft", 1)[0]
    waiting_button = waiting_button[waiting_button.rfind("<button") :]
    assert " disabled" in waiting_button or 'disabled="True"' in waiting_button

    filled = _matrix(
        _field(
            "package.net_weight",
            ComparisonFieldStatus.MISMATCH,
            selected_value="24750.0000 KGS",
        ),
        _field(
            "country.origin_country",
            ComparisonFieldStatus.MISSING,
            required=True,
            selected_value="TR",
        ),
    )
    ready = to_xml(render_flow_diffs_page("job-origin", filled))
    ready_button = ready.split("To the draft", 1)[0]
    ready_button = ready_button[ready_button.rfind("<button") :]
    assert " disabled" not in ready_button
    assert 'disabled="True"' not in ready_button
    assert "Origin is saved for the draft." in ready


def test_origin_pick_status_refreshes_footer_without_replacing_body() -> None:
    """Saving origin must emit top-level OOB nodes so HTMX 2 can enable To-draft."""

    set_lang("en")
    from app.pages.batch_flow.diffs import origin_pick_status_partial

    html = origin_pick_status_partial(
        "job-origin-save",
        _matrix(
            _field(
                "country.origin_country",
                ComparisonFieldStatus.MISSING,
                required=True,
                selected_value="TR",
            ),
        ),
    )
    assert isinstance(html, str)
    assert "Origin is saved for the draft." in html
    assert html.count("hx-swap-oob") >= 2
    assert 'id="flow-diffs-footer"' in html
    footer_start = html.find("<div")
    assert footer_start != -1
    footer_open = html[footer_start : html.find(">", footer_start) + 1]
    assert "hx-swap-oob" in footer_open
    assert 'id="flow-diffs-footer"' in footer_open
    status_idx = html.find('id="flow-diffs-origin-status"')
    assert status_idx != -1
    status_open_start = html.rfind("<", 0, status_idx)
    status_open = html[status_open_start : html.find(">", status_idx) + 1]
    assert "hx-swap-oob" in status_open
    assert " disabled" not in html.split("To the draft", 1)[0][
        html.split("To the draft", 1)[0].rfind("<button") :
    ]
    assert 'id="flow-diffs-body"' not in html


def test_flow_approve_after_diffs_despite_workbench_gate() -> None:
    """Resolved diffs must still bind an approval when row anchors are missing."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    ledger, command_log = initialize_packet_review_state(
        packet_id="flow-approve-1",
        owner_id="owner-1",
        bundle=bundle,
    )
    snapshot = ledger.current_snapshot
    stripped = tuple(
        row.model_copy(update={"observation_ids": ()})
        for row in snapshot.reviewed_rows
    ) or (ReviewedGoodsRow(line_id="line-1", description="HDPE"),)
    rebuilt = ReviewedPacketSnapshot.build(
        snapshot_id=snapshot.snapshot_id,
        packet_id=snapshot.packet_id,
        owner_id=snapshot.owner_id,
        revision=snapshot.revision,
        base_artifact_hashes=dict(snapshot.base_artifact_hashes),
        command_log_position=snapshot.command_log_position,
        reviewed_values=dict(snapshot.reviewed_values),
        reviewed_rows=stripped,
        line_set_snapshot=snapshot.line_set_snapshot,
        reviewed_entities=snapshot.reviewed_entities,
        reviewed_links=snapshot.reviewed_links,
        reviewed_charge_allocations=snapshot.reviewed_charge_allocations,
        reviewed_conflicts=snapshot.reviewed_conflicts,
        reviewed_conflict_field_keys=snapshot.reviewed_conflict_field_keys,
        reviewed_document_roles=snapshot.reviewed_document_roles,
        reviewed_missing_information=snapshot.reviewed_missing_information,
        reviewed_ocr_draft=snapshot.reviewed_ocr_draft,
        issues=snapshot.issues,
        schema_versions=dict(snapshot.schema_versions),
        actor_id=snapshot.actor_id,
        created_at=snapshot.created_at,
    )
    job = BatchJob(
        job_id="flow-approve-1",
        owner_id="owner-1",
        document_bundle=bundle,
        status=JobStatus.AWAITING_REVIEW,
        error=_PACKET_INCONSISTENCY_ERROR,
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="flow-approve-1",
            owner_id="owner-1",
        ).add_snapshot(rebuilt),
        packet_review_command_log=command_log,
    )
    apply_diff_value_pick(
        job,
        field_key="country.origin_country",
        value="TR",
        actor_id="reviewer-1",
    )
    assert build_material_approval_gate(job).can_approve is False
    assert (
        approve_packet_after_flow_diffs(
            job,
            actor_id="reviewer-1",
            reason="flow_proceed",
        )
        is True
    )
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is not None

    set_lang("en")
    html = to_xml(_draft_body({}, job))
    assert "flow-spinner" in html
    assert 'hx-get="/batch/flow/flow-approve-1/draft/body"' in html
    assert "highlighted packet inconsistency" not in html

