"""Unit coverage for the agentic 4-screen batch flow (upload → draft)."""

from __future__ import annotations

from types import SimpleNamespace

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.declaration import (
    DeclarationFieldView,
    build_declaration_field_views,
    render_declaration_body,
    render_export_modal,
)
from app.pages.batch_flow.diffs import UnknownDocumentCard, render_flow_diffs_page
from app.pages.batch_flow.draft import render_flow_draft_body, render_flow_draft_pending
from app.pages.batch_flow.scan import ScanView, build_scan_view, render_flow_scan_page
from app.pages.batch_flow.upload import render_flow_upload_page
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    ComparisonSourceValue,
    ComparisonValueOption,
    PacketComparisonField,
    PacketComparisonMatrix,
)
from customs_assistant.batch.models import ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog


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
    analyze_markup = html.split('hx-post="/batch/flow/analyze"', 1)[1][:240]
    assert "disabled" not in analyze_markup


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
    assert "To the differences" in html
    assert "/batch/flow/diffs-1/diffs" in html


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
    assert "Continue with flagged differences" in html
    assert "To the draft" in html
    assert "disabled" in html


def test_draft_pending_polls_until_decision_items_exist() -> None:
    """Draft waits for classification/origin/valuation without a fake table."""

    set_lang("en")
    html = to_xml(render_flow_draft_pending("job-pending"))

    assert "Preparing the draft" in html
    assert 'hx-get="/batch/flow/job-pending/draft/body"' in html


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
    assert "/batch/flow/job-draft/sheet/taric/1" in html
    assert "/batch/flow/job-draft/sheet/origin/1" in html
    assert "/batch/flow/job-draft/sheet/value/1" in html
    assert "Download draft XML" in html
    assert "Full declaration" in html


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

    assert "waiting for required fields" in html.lower()
    assert "Lodging customs office" in html
    assert "Fill in and download XML" in html
