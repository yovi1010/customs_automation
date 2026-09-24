"""Unit coverage for the agentic 4-screen batch flow (upload → draft)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fasthtml.common import Div
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.source_review import render_draft_source_review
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
    packet_has_atr_evidence,
    render_flow_draft_body,
    render_flow_draft_page,
    render_flow_draft_pending,
    render_origin_sheet,
    render_taric_sheet,
    render_value_sheet,
)
from app.pages.batch_flow.routes import (
    _DRAFT_FREE_TEXT_KEYS,
    _LODGING_XML_PATH,
    _auto_confirm_and_start,
    _draft_body,
    _effective_type_overlays,
    _export_modal,
    _htmx_redirect,
    _job_error_is_blocking,
    _localize_job_error,
    _posted_scan_document_type,
    _scan_continue_redirect,
    _scan_view,
    _seed_scan_file_types,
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
    humanize_fact_value,
    merge_filename_type_hints,
    render_document_preview,
    render_flow_scan_page,
    render_scan_list_panel,
    scan_completed_files_have_types,
    scan_type_field_name,
    split_scan_facts,
    source_filename,
)
from app.pages.batch_flow.ui import FLOW_CSS, flow_busy_overlay, flow_stepper
from app.pages.batch_flow.upload import render_flow_upload_page
from app.routes.batch_flow_resolution import (
    apply_diff_value_pick,
    changed_scan_type_overrides,
    flow_visible_diffs_resolved,
)
from app.routes.batch_review_surface import (
    append_packet_review_command,
    approve_packet_after_flow_diffs,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    InvoiceDeclarationFacts,
    PackageDeclarationFacts,
    PartyDeclarationFacts,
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
from customs_assistant.batch.duty_treatment import (
    EU_ORIGIN_NO_IMPORT_DUTY,
    EU_TR_CUSTOMS_UNION_ATR,
)
from customs_assistant.batch.models import (
    BatchJob,
    BatchReviewerOverrideRecord,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
)
from customs_assistant.core.models import EvidenceProvenance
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
    if options:
        sources = list(sources or [])
        for option in options:
            for document in option.source_documents:
                if not any(source.source_document == document and source.value_text == option.value_text for source in sources):
                    sources.append(ComparisonSourceValue(source_document=document, value_text=option.value_text,
                                   option_id=option.option_id, suggested=option.suggested, excerpt=option.value_text))
    elif sources and status == ComparisonFieldStatus.MISMATCH:
        options = [ComparisonValueOption(option_id=f"fixture-{i}", value_text=source.value_text,
                   source_documents=[source.source_document]) for i, source in enumerate(sources)]
    if sources is None and agreed_value:
        sources = [ComparisonSourceValue(source_document=document, value_text=agreed_value)
                   for document in ("invoice.pdf", "supporting.pdf")]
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
    assert "min-height: 100dvh !important" in FLOW_CSS
    assert "#flow-root { min-height: calc(100dvh - 56px); }" in FLOW_CSS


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
    assert 'hx-target="#flow-root"' in html
    assert 'hx-swap="outerHTML"' in html
    assert 'data-flow-remove-file="true"' in html
    assert 'id="flow-file-row-2"' in html
    assert "htmx:beforeRequest" in html
    assert "htmx:responseError" in html
    assert "hx-delete=" not in html


def test_upload_delete_returns_updated_flow_without_page_redirect(monkeypatch) -> None:
    """Removing a file refreshes only the batch workspace instead of navigating."""

    import app.main as app_main
    from starlette.testclient import TestClient

    remaining = [
        {"id": 1, "filename": "invoice.pdf", "is_primary": True, "size_bytes": 2048}
    ]
    deleted: list[tuple[str, int]] = []

    class FakeBatchFiles:
        def delete_for_owner(self, owner_id: str, file_id: int) -> bool:
            deleted.append((owner_id, file_id))
            return True

    monkeypatch.setattr(app_main, "batch_retention_service", None)
    monkeypatch.setattr(app_main, "batch_files", FakeBatchFiles())
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _owner_id: remaining)
    monkeypatch.setattr(app_main, "_clear_ocr_file_cache", lambda _file_id: None)

    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/file/2/delete",
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert 'id="flow-root"' in response.text
    assert "invoice.pdf" in response.text
    assert "cmr.pdf" not in response.text
    assert len(deleted) == 1
    assert deleted[0][1] == 2


def test_document_preview_uses_responsive_reading_surface() -> None:
    """PDF review should use the available viewport instead of a small fixed modal."""

    html = to_xml(render_document_preview(17, "supporting.pdf", "application/pdf"))

    assert 'class="flow-modal-back flow-preview-back"' in html
    assert "/batch/file/17/stream#page=1&amp;view=FitH" in html
    assert "height:100%;width:100%;" in html
    assert re.search(r'class="flow-viewer-b">\s*<iframe', html)
    assert 'title="supporting.pdf"' in html
    assert "width: min(1440px, calc(100vw - 32px))" in FLOW_CSS
    assert "height: min(960px, calc(100dvh - 32px))" in FLOW_CSS
    assert "@media (max-width: 640px)" in FLOW_CSS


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
    invoice_block = html.split("01_invoice.pdf", 1)[1].split("02_cmr.pdf", 1)[0]
    assert "flow-type-select" in invoice_block
    assert "/batch/flow/file/135/type" in invoice_block
    assert "Classifying" not in invoice_block
    assert "OCR and analysis" not in invoice_block
    cmr_block = html.split("02_cmr.pdf", 1)[1]
    assert "OCR and analysis" in cmr_block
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
    assert "Open draft" in to_xml(render_flow_scan_page(view))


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
    assert 'hx-post="/batch/flow/diffs-1/scan/continue"' in html or "/batch/flow/diffs-1/scan/continue" in html
    assert 'hx-target="#flow-root"' in html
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


def test_scan_prefers_transit_declaration_over_attached_item_list() -> None:
    """A T1 packet row uses the declaration, even when page order is reversed."""

    set_lang("en")
    records = (
        SimpleNamespace(
            filename="transit.pdf#pages=2",
            parent_filename="transit.pdf",
            source_file_id=20,
            document_id="transit-items",
            document_type=SimpleNamespace(value="transit_item_list"),
            role=SimpleNamespace(value="supporting_transport"),
        ),
        SimpleNamespace(
            filename="transit.pdf#pages=1",
            parent_filename="transit.pdf",
            source_file_id=20,
            document_id="transit-declaration",
            document_type=SimpleNamespace(value="transit_declaration"),
            role=SimpleNamespace(value="supporting_transport"),
        ),
    )

    row = aggregate_scan_documents(records)[0]

    assert row.type_value == "transit_declaration"
    assert row.document_id == "transit-declaration"
    assert row.type_label == "Transit declaration"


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
    assert re.search(r"<select\b[^>]*\sdisabled(?:\s|=|>)", cmr_block) is None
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
    assert ("party.buyer", "Party Buyer", "Buyer Ltd") in view.facts
    assert ("invoice.total_amount", "Invoice Total_Amount", "25712.50 EUR") in view.facts
    assert all("adress" not in value.casefold() for _, _, value in view.facts)


def test_scan_validation_block_with_bundle_opens_repairable_draft() -> None:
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

    assert view.phase == "ready_draft"
    assert "To differences" not in html
    assert "Open draft" in html
    assert "needs a review before a draft" not in html.lower()
    assert "CMR.pdf#pages=1: 935" not in html


def test_diffs_screen_renders_only_meaningful_conflicts_and_correlated_sources() -> None:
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
    assert "scan.pdf" not in html
    assert "Leave as undetermined" not in html
    assert "Balkan Polymers AD" in html
    assert "was not extracted" not in html
    assert "0 missing" not in html.lower()
    assert "Continue with flagged differences" not in html
    assert "Open draft" in html
    assert "<details" in html.lower()
    assert "Origin is saved for the draft." not in html
    assert 'hx-post="/batch/flow/job-9/diffs/pick"' in html
    assert 'hx-swap="none"' in html
    assert 'hx-target="#flow-diffs-body"' not in html
    assert 'hx-select="#flow-diffs-body"' not in html
    assert "country.origin_country" not in html
    assert "disabled" in html  # The genuine weight conflict is unresolved.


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
    assert 'name="kind" value="duty"' in html
    assert "Enter duty rate manually" in html
    assert "Download draft XML" in html
    assert "/batch/flow/job-draft/export/modal" in html


def test_draft_seeds_invoice_ref_from_extracted_invoice_number() -> None:
    """Shipment Фактура uses extracted invoice.invoice_number when the reviewer left it blank."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=25712.50,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    matrix = _matrix(
        _field(
            "invoice.invoice_number",
            ComparisonFieldStatus.MATCH,
            required=False,
            agreed_value="PAT2024000000118",
        ),
        _field(
            "invoice.total_amount",
            ComparisonFieldStatus.MATCH,
            agreed_value="25712.50 EUR",
        ),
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

    assert "PAT2024000000118" in html
    assert '"field_key": "flow.invoice_ref"' in html
    assert "25712.50 EUR" in html
    assert "EUR · 25712.50 EUR" not in html


def test_draft_reviewer_invoice_ref_overrides_extracted_number() -> None:
    """A typed flow.invoice_ref snapshot value wins over the extracted invoice number."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=25712.50,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=_matrix(
                _field(
                    "invoice.invoice_number",
                    ComparisonFieldStatus.MATCH,
                    required=False,
                    agreed_value="PAT2024000000118",
                )
            ),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
            reviewed_values={"flow.invoice_ref": "MANUAL-INV-1"},
        )
    )

    assert "MANUAL-INV-1" in html
    assert "PAT2024000000118" not in html.split('id="flow-source-review"')[0]
    assert "PAT2024000000118" in html  # Original evidence remains inspectable.


def test_draft_duty_cell_explains_missing_procedure_in_bulgarian() -> None:
    """An unresolved procedure is a short reviewer action, not backend prose."""
    from app.pages.batch_flow.draft import _duty_cell
    from customs_assistant.core.regulatory_context import TaricRegulatoryContext

    set_lang("bg")
    item = ProcessedLineItem(
        line_number=1, taric_code="3901209000", description="Synthetic resin",
        duty_review_reason="Historical TARIC measure discovery completed, but applicability context is missing.",
    )
    job = SimpleNamespace(regulatory_context=TaricRegulatoryContext(), customs_procedure=None)
    html = to_xml(_duty_cell("synthetic-job", item, job=job))
    assert "Потвърдете митническия режим" in html
    assert "flow-duty-unavailable" in html
    assert "Historical TARIC" not in html
    assert 'value="0"' not in html


def test_draft_duty_cell_offers_manual_rate_when_taric_unavailable() -> None:
    """Unavailable duty uses the compact manual-entry state in both languages."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=25712.50,
        currency="EUR",
        duty_rate=None,
        missing_information=["taric_duty"],
        regulatory_warnings=["Retry TARIC/NTM enrichment"],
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

    assert "Enter duty rate manually" in html
    assert "TARIC timed out" not in html
    assert "flow-duty-unavailable" in html
    assert "flow-duty-rate" in html
    set_lang("bg")
    bg_html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=_matrix(),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
        )
    )
    assert "Въведете ставка ръчно" in bg_html or "Въведете ставката ръчно" in bg_html
    assert "TARIC не отговори" not in bg_html


def test_flow_localizes_idempotency_reuse_instead_of_raw_exception() -> None:
    """Draft field collisions must not dump the review-log exception into the footer."""

    set_lang("en")
    message = _localize_job_error("idempotency key was reused with a different payload")
    assert "idempotency key" not in message
    assert "Reload the page" in message
    set_lang("bg")
    bg_message = _localize_job_error("idempotency key was reused with a different payload")
    assert "Презаредете страницата" in bg_message


def test_flow_localizes_resume_errors_instead_of_draft_blocked() -> None:
    """Resume status failures must not look like a packet-review gate."""

    set_lang("en")
    resume_message = _localize_job_error(
        "Only an awaiting-review packet can enter the approved decision stage."
    )
    assert "packet needs review" not in resume_message.casefold()
    assert "cannot restart" in resume_message.casefold()
    unknown = _localize_job_error("Some unknown English proceed failure.")
    assert "packet needs review" not in unknown.casefold()
    assert "could not be opened" in unknown.casefold()
    storage = _localize_job_error("approved-stage resume requires durable batch storage")
    assert "batch storage" in storage.casefold()
    set_lang("bg")
    bg_unknown = _localize_job_error("Some unknown English proceed failure.")
    assert "Пакетът се нуждае от преглед" not in bg_unknown
    assert "не можа да се отвори" in bg_unknown


def test_draft_duty_cell_shows_stored_zero_percent() -> None:
    """Official 0% is shown as 0, not the timeout placeholder."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Passenger car",
        taric_code="8703809000",
        origin_country="TR",
        customs_value=10000.0,
        currency="EUR",
        duty_rate=0.0,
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

    assert 'value="0"' in html
    assert "TARIC timed out — retry the duty lookup" not in html
    set_lang("en")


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


def test_draft_duty_cell_shows_atr_hint_only_for_customs_union_basis() -> None:
    """A.TR 0% uses the customs-union hint, not the intra-EU exempted badge."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
        proof_of_origin="A.TR",
        customs_value=100.0,
        currency="EUR",
        duty_rate=0.0,
        duty_treatment_basis=EU_TR_CUSTOMS_UNION_ATR,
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
    assert "0% with A.TR still needs a check" in html
    assert "0% exempted" not in html


def test_draft_duty_cell_does_not_show_atr_hint_for_preferential_zero() -> None:
    """EUR.1 / preferential 0% must not reuse the A.TR duty hint."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Steel bolts",
        taric_code="7318159500",
        origin_country="GB",
        proof_of_origin="EUR.1",
        customs_value=100.0,
        currency="EUR",
        duty_rate=0.0,
        duty_treatment_basis="PREFERENTIAL_AGREEMENT",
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
    assert "0% with A.TR still needs a check" not in html
    assert "0% exempted" not in html


def test_origin_sheet_shows_dispatch_without_atr_banner_on_eur1_packet() -> None:
    """Dispatch is always shown; the A.TR warning only appears when A.TR is present."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Steel bolts",
        origin_country="GB",
        proof_of_origin="EUR.1",
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(render_origin_sheet("job-draft", item, dispatch_country="NO"))
    assert "Dispatch country" in html
    assert "NO" in html
    assert "A.TR does not prove origin" not in html


def test_origin_sheet_shows_missing_dispatch_and_atr_warning() -> None:
    """A.TR packets still show the free-circulation warning when dispatch is missing."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        origin_country="DE",
        proof_of_origin="A.TR",
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(render_origin_sheet("job-draft", item))
    assert "A.TR does not prove origin" in html
    assert "Not extracted" in html


def test_draft_table_splits_quantity_and_uses_plain_inputs() -> None:
    """Packages, net, and gross are separate chip columns with document source labels."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE pipe",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=25712.5,
        currency="EUR",
        quantity=23375,
        unit="KGS",
        package_count="935",
        net_mass="23375 KGS",
        gross_mass="23923 KGS",
        source_provenance=[
            EvidenceProvenance(source_document="invoice.pdf", field_path="goods.description"),
        ],
        status=ItemStatus.SUCCESS,
    )
    matrix = _matrix(
        _field(
            "package.package_count",
            ComparisonFieldStatus.MATCH,
            agreed_value="935",
            sources=[
                ComparisonSourceValue(source_document="packing_list.pdf", value_text="935"),
            ],
        ),
        _field(
            "package.net_weight",
            ComparisonFieldStatus.MATCH,
            agreed_value="23375 KGS",
            sources=[
                ComparisonSourceValue(source_document="invoice.pdf", value_text="23375 KGS"),
            ],
        ),
        _field(
            "package.gross_weight",
            ComparisonFieldStatus.MATCH,
            agreed_value="23923 KGS",
            sources=[
                ComparisonSourceValue(
                    source_document="packing_list.pdf", value_text="23923 KGS"
                ),
            ],
        ),
        _field(
            "country.origin_country",
            ComparisonFieldStatus.MATCH,
            agreed_value="DE",
            sources=[
                ComparisonSourceValue(source_document="invoice.pdf", value_text="DE"),
            ],
        ),
        _field("party.seller", ComparisonFieldStatus.MATCH, agreed_value="PLASMAR"),
    )
    html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=matrix,
            worksheet=None,
            flagged=False,
            lodging_office="",
            diffs_seen=True,
        )
    )

    assert ">Packages</th>" in html or ">Packages<" in html
    assert "Net (kg)" in html
    assert "Gross (kg)" in html
    assert ">Quantity</th>" not in html
    assert "flow-qty-field" not in html
    assert "flow-measure-chip" in html
    assert "flow-cell-plain" not in html
    assert "flow-source-hint" not in html
    assert "from invoice" in html
    assert 'hx-post="/batch/flow/job-draft/line/1/goods"' in html
    assert '"field": "package_count"' in html
    assert '"field": "net_mass"' in html
    assert '"field": "gross_mass"' in html
    assert '"field_key": "package.package_count"' not in html.split("<table", 1)[-1]
    assert "From A.TR" in html
    assert 'placeholder="Packages"' not in html
    assert 'placeholder="Gross"' not in html
    assert "flow-kv-field" in html
    assert "flow-num" in html
    assert "Differences were applied" not in html
    assert "is-missing" in html
    assert "align-items: flex-start" in FLOW_CSS
    assert "appearance: none" in FLOW_CSS
    assert "flow-badge" in html.split("Exporter", 1)[-1].split("Importer", 1)[0]
    assert "From the invoice" not in html.split("<table", 1)[-1]
    assert "From packing list" not in html.split("<table", 1)[-1]
    assert 'placeholder="Enter office..."' in html
    assert "is-blocking" in html
    assert "#flow-draft-body input.flow-text:hover" in FLOW_CSS
    assert "#flow-draft-body input.flow-text:focus-visible" in FLOW_CSS


def test_draft_origin_chip_says_typed_for_reviewer_overlay() -> None:
    """Origin typed on diffs must not keep the invoice source label."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE pipe",
        taric_code="3917290011",
        origin_country="DE",
        customs_value=25712.5,
        currency="EUR",
        quantity=23375,
        unit="KGS",
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=_matrix(
                _field(
                    "country.origin_country",
                    ComparisonFieldStatus.MISSING,
                    required=True,
                ),
            ),
            worksheet=None,
            flagged=False,
            lodging_office="",
            reviewed_values={"country.origin_country": "DE"},
            diffs_seen=True,
        )
    )
    origin_at = html.index('hx-get="/batch/flow/job-draft/sheet/origin/1"')
    origin_cell = html[origin_at : origin_at + 500]
    assert "typed" in origin_cell
    assert "from invoice" not in origin_cell
    assert "flow-measure-chip" in html
    assert 'placeholder="Packages"' not in html
    assert 'placeholder="Gross"' not in html


def test_draft_origin_chip_uses_source_document_when_extracted() -> None:
    """Extracted origin keeps a document label, not typed."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE pipe",
        taric_code="3917290011",
        origin_country="DE",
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
                    agreed_value="DE",
                    sources=[
                        ComparisonSourceValue(
                            source_document="PAT2024000000118.pdf",
                            value_text="DE",
                        ),
                    ],
                ),
            ),
            worksheet=None,
            flagged=False,
            lodging_office="",
            diffs_seen=True,
        )
    )
    assert "from PAT2024000000118.pdf" in html
    assert "typed" not in html


def test_draft_atr_note_only_when_packet_has_atr() -> None:
    """A.TR copy lives on the origin sheet, not as a draft footer."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    hidden = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=_matrix(),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
        )
    )
    assert "A.TR is separate evidence of free circulation" not in hidden
    shown = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[item],
            matrix=_matrix(),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
            show_atr_note=True,
        )
    )
    assert "A.TR is separate evidence of free circulation" not in shown
    sheet = to_xml(
        render_origin_sheet(
            "job-draft",
            ProcessedLineItem(
                line_number=1,
                description="HDPE",
                taric_code="3901209000",
                origin_country="DE",
                proof_of_origin="A.TR",
                customs_value=100.0,
                currency="EUR",
                status=ItemStatus.SUCCESS,
            ),
        )
    )
    assert "A.TR does not prove origin" in sheet
    assert packet_has_atr_evidence(
        items=(),
        document_types=("atr_movement_certificate",),
    )
    assert packet_has_atr_evidence(filenames=("A_TR.pdf",))
    assert not packet_has_atr_evidence(filenames=("packing_list.pdf",))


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


def test_xml_export_modal_keeps_downloads_when_lodging_office_missing() -> None:
    """Missing lodging office is a warning; XML and Excel stay downloadable."""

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

    assert "Unsigned, incomplete, and not for filing" in html
    assert "Lodging customs office" in html
    assert "Download draft XML" in html
    assert "/batch/flow/job-xml/export/xml" in html
    assert "/batch/export/job-xml/excel" in html
    assert "Fill in and download XML" not in html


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
    assert "packing_list.pdf" in html
    assert "Values without an independent comparison" in html


def test_draft_missing_cards_use_field_specific_copy() -> None:
    """Missing invoice value and weights must not share one customs-value note."""

    set_lang("en")
    html = to_xml(
        render_draft_source_review(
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


def test_draft_origin_missing_card_does_not_claim_packet_absence() -> None:
    """Origin missing copy must not say the packet has no country of origin."""

    set_lang("en")
    html = to_xml(
        render_draft_source_review(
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

    assert "not extracted" in html
    assert "found in the packet" not in html
    assert "certificate of origin may already be in the packet" not in html
    assert "OCR did not read" not in html
    assert "ISO country" in html
    assert "Confirm the document type" not in html


def test_draft_singleton_ambiguity_has_source_correction() -> None:
    """A one-option weight card must not say documents disagree."""

    set_lang("en")
    html = to_xml(
        render_draft_source_review(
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

    assert "Package Net_Weight" in html and "/draft/review-field" in html
    assert "Documents disagree" not in html
    assert "Check" in html or "check" in html
    assert "23.375,00 KGS" in html


def test_scan_inspection_certificate_is_a_dropdown_type() -> None:
    """Inspection certificates must be selectable instead of falling through to invoice."""

    set_lang("en")
    assert "inspection_certificate" in FLOW_SCAN_TYPE_VALUES
    assert document_type_label("inspection_certificate") == "Inspection certificate"


def test_scan_dropdown_includes_packet_certificate_types() -> None:
    """Health, insurance, quality, and NOA must be selectable before Other."""

    set_lang("en")
    for value in (
        "insurance_certificate",
        "health_certificate",
        "certificate_of_quality",
        "notice_of_arrival",
        "certificate_of_analysis",
    ):
        assert value in FLOW_SCAN_TYPE_VALUES
        assert FLOW_SCAN_TYPE_VALUES.index(value) < FLOW_SCAN_TYPE_VALUES.index("other")
    assert FLOW_SCAN_TYPE_VALUES[-2:] == ("other", "unknown")
    assert document_type_label("health_certificate") == "Health certificate"
    assert document_type_label("insurance_certificate") == "Insurance certificate"
    set_lang("bg")
    assert document_type_label("health_certificate") == "Здравен сертификат"


def test_scan_dropdown_includes_customs_and_transit_types() -> None:
    """Existing declaration models must be available for reviewer correction."""

    set_lang("en")
    for value in (
        "customs_declaration",
        "transit_declaration",
        "transit_item_list",
    ):
        assert value in FLOW_SCAN_TYPE_VALUES
        assert FLOW_SCAN_TYPE_VALUES.index(value) < FLOW_SCAN_TYPE_VALUES.index("other")
    assert document_type_label("transit_declaration") == "Transit declaration"
    assert document_type_label("transit_item_list") == "Transit item list"
    set_lang("bg")
    assert document_type_label("transit_declaration") == "Транзитна декларация"


def test_scan_other_type_lets_uncertain_files_continue() -> None:
    """Other is a confirmed type; Undetermined is not."""

    set_lang("en")
    assert "other" in FLOW_SCAN_TYPE_VALUES
    assert FLOW_SCAN_TYPE_VALUES[-2:] == ("other", "unknown")
    assert document_type_label("other") == "Other"
    set_lang("bg")
    assert document_type_label("other") == "Друг"

    invoice = ScanDocumentRow(
        filename="commercial_invoice.pdf",
        file_id=1,
        status="done",
        type_value="commercial_invoice",
        type_label="Commercial invoice",
    )
    other = ScanDocumentRow(
        filename="declaration_temp_storage.pdf",
        file_id=2,
        status="done",
        type_value="other",
        type_label="Other",
    )
    unknown = ScanDocumentRow(
        filename="declaration_temp_storage.pdf",
        file_id=2,
        status="done",
        type_value="unknown",
        type_label="Undetermined",
        is_unknown=True,
    )
    assert scan_completed_files_have_types(
        ScanView(phase="ready_types", documents=(invoice, other), done_count=2, total_count=2)
    )
    assert not scan_completed_files_have_types(
        ScanView(phase="ready_types", documents=(invoice, unknown), done_count=2, total_count=2)
    )
    html = to_xml(
        render_scan_list_panel(
            ScanView(phase="ready_types", documents=(invoice, other), done_count=2, total_count=2)
        )
    )
    assert 'value="other"' in html
    assert "Друг" in html
    assert 'hx-select="#flow-scan-panel"' not in html
    set_lang("en")


@pytest.mark.parametrize("created", [True, False])
def test_auto_confirm_posts_primary_document_identity(
    monkeypatch: pytest.MonkeyPatch, created: bool,
) -> None:
    """Scan confirm must send the legacy identity fields reconciliation needs."""

    import app.main as app_main

    files = [
        {"id": 12, "filename": "cmr.pdf", "is_primary": False},
        {"id": 11, "filename": "commercial_invoice.pdf", "is_primary": True},
    ]
    launched: list[object] = []
    saved = []
    monkeypatch.setattr(app_main.batch_processor, "save_authorized_job", lambda job: saved.append(job.model_copy(deep=True)))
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
    monkeypatch.setattr(app_main, "_stored_review_state", lambda _files: {
        11: {"field_document_review_confirmation_at": "2026-09-23T10:00:00+00:00"}
    })
    monkeypatch.setattr(app_main, "_persist_review_state", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(
        app_main.batch_processor,
        "reserve_job",
        lambda **_kwargs: SimpleNamespace(job_id="job-agentic", created=created),
    )
    monkeypatch.setattr(app_main, "_launch_confirmed_batch_finalization", launched.append)
    monkeypatch.setattr(app_main, "_retention_epoch_by_job", {})

    monkeypatch.setattr(app_main.batch_processor, "jobs", {
        "job-agentic": BatchJob(job_id="job-agentic", status="blocked_before_decision", extraction_profile_name="mistral_luna_v1",
                                extraction_profile_version="mistral_luna_v1.profile.v1")
    })

    job_id = _auto_confirm_and_start(
        app_main,
        {
            "session_id": "sess-1",
            "flow_scan_file_types": {
                "11": "commercial_invoice",
                "12": "cmr",
            },
        },
        files,
    )

    assert job_id == "job-agentic"
    assert len(launched) == 1
    if not created:
        assert saved[0].status.value == "processing"
        assert saved[0].packet_finalization.status.value == "queued"
    request = launched[0]
    assert request.extraction_profile_name == "mistral_luna_v1"
    assert request.extraction_profile_version == "mistral_luna_v1.profile.v1"
    assert request.form["document_file_id"] == "11"
    assert request.form["document_filename"] == "commercial_invoice.pdf"
    assert request.ocr_text == "INVOICE OCR"
    assert request.file_type_overrides == (
        (11, "commercial_invoice"),
        (12, "cmr"),
    )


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
    assert 'id="flow-diffs-footer"' not in html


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
    assert "flow-stage" not in pick.text
    assert pick.headers.get("HX-Reswap") == "none"
    assert pick.headers.get("HX-Retarget") in (None, "")
    assert pick.headers.get("HX-Push-Url") == "false"
    assert 'id="flow-diffs-footer"' in pick.text
    assert "hx-swap-oob" in pick.text
    assert 'id="flow-diffs-body"' not in pick.text
    assert "<html" not in pick.text.casefold()
    assert "Reviewed packet snapshot is not available." not in pick.text
    assert stored is not None
    assert stored.packet_snapshot_ledger is not None
    assert stored.packet_snapshot_ledger.snapshots


def test_diffs_empty_pick_rerenders_body_instead_of_204(monkeypatch) -> None:
    """An empty radio value must not swap Differences away; it only refreshes chrome."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    set_lang("en")
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-diffs-empty-1",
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
            data={"field_key": "party.seller", "value": ""},
        )

    assert pick.status_code == 200
    assert "flow-stage" not in pick.text
    assert pick.headers.get("HX-Reswap") == "none"
    assert pick.headers.get("HX-Retarget") in (None, "")
    assert 'id="flow-diffs-footer"' in pick.text
    assert "hx-swap-oob" in pick.text
    assert 'id="flow-diffs-body"' not in pick.text
    assert "<html" not in pick.text.casefold()


def test_diffs_choice_with_braces_still_renders() -> None:
    """A value that looks like a format dict must not crash the diffs cards."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_page(
            "job-braces",
            _matrix(
                _field(
                    "party.seller",
                    ComparisonFieldStatus.MISMATCH,
                    options=[
                        ComparisonValueOption(
                            option_id="invoice",
                            value_text="{'name': 'Seller GmbH'}",
                            source_documents=["invoice.pdf"],
                        ),
                        ComparisonValueOption(
                            option_id="cmr",
                            value_text="Seller GmbH",
                            source_documents=["CMR"],
                        ),
                    ],
                ),
                _field(
                    "country.origin_country",
                    ComparisonFieldStatus.MISSING,
                    required=True,
                ),
            ),
        )
    )
    assert "Seller GmbH" in html
    assert "was not extracted" not in html
    assert 'id="flow-diffs-body"' in html


def test_diffs_pick_last_option_keeps_other_questions(monkeypatch) -> None:
    """Choosing one radio must not replace the Differences questions."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    set_lang("en")
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-diffs-last-pick",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        page = client.get(
            f"/batch/flow/{job.job_id}/diffs",
            headers={"HX-Request": "true"},
        )
        pick = client.post(
            f"/batch/flow/{job.job_id}/diffs/pick",
            data={"field_key": "party.seller", "value": "Synthetic Seller GmbH"},
            headers={"HX-Request": "true"},
        )

    assert page.status_code == 200
    assert "flow-stage" in page.text
    assert "origin" in page.text.casefold()
    assert pick.status_code == 200
    assert pick.headers.get("HX-Push-Url") == "false"
    assert pick.headers.get("HX-Retarget") in (None, "")
    assert pick.headers.get("HX-Reswap") == "none"
    assert "flow-stage" not in pick.text
    assert 'id="flow-diffs-footer"' in pick.text
    assert "hx-swap-oob" in pick.text
    assert 'hx-select="#flow-diffs-body"' not in pick.text
    assert 'id="flow-diffs-body"' not in pick.text
    assert "<html" not in pick.text.casefold()


def test_diffs_pick_unexpected_error_keeps_body(monkeypatch) -> None:
    """A crashed pick must leave the questions in place and only refresh chrome."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    set_lang("en")
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("pick boom")

    monkeypatch.setattr(
        "app.pages.batch_flow.routes.apply_diff_value_pick",
        _boom,
    )
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-diffs-pick-crash",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        pick = client.post(
            f"/batch/flow/{job.job_id}/diffs/pick",
            data={"field_key": "party.seller", "value": "Synthetic Seller GmbH"},
            headers={"HX-Request": "true"},
        )

    assert pick.status_code == 200
    assert "flow-stage" not in pick.text
    assert pick.headers.get("HX-Reswap") == "none"
    assert pick.headers.get("HX-Retarget") in (None, "")
    assert pick.headers.get("HX-Push-Url") == "false"
    assert 'id="flow-diffs-footer"' in pick.text
    assert "hx-swap-oob" in pick.text
    assert 'id="flow-diffs-body"' not in pick.text
    assert "<html" not in pick.text.casefold()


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
    assert "is-missing" in empty_office
    assert "is-blocking" in empty_office
    assert 'placeholder="Enter office..."' in empty_office
    assert "lodging customs office is missing" not in empty_office.lower()
    assert "TARIC, origin and value suggestions are not a legal decision" not in empty_office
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
    assert "Differences were applied" not in resolved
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
    assert "flagged differences" not in flagged.lower()
    assert "/batch/flow/job-draft/diffs" in flagged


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
    assert "flowUploadFiles" in html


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
    from app.pages.batch_flow.diffs import render_flow_diffs_footer
    footer_html = to_xml(render_flow_diffs_footer("job-9", matrix))
    assert footer_html.count('class="flow-btn flow-btn-primary"') == 1
    assert footer_html.count('class="flow-btn flow-btn-secondary"') == 1
    assert "Continue with flagged differences" not in html
    assert 'id="flow-busy"' in html
    assert 'hx-post="/batch/flow/job-9/proceed"' in html
    assert 'hx-target="#flow-root"' in html


def test_xml_export_modal_hides_schema_labels_under_technical_details() -> None:
    """Readiness leftovers sit in a collapsed block; downloads stay visible."""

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

    assert "Lodging customs office" in html
    assert "Technical details" in html
    assert "<details" in html.lower()
    assert "Sender code" in html
    assert "Download draft XML" in html
    assert "/batch/export/job-xml/excel" in html
    assert "Fill in and download XML" not in html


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

    named = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[
                ProcessedLineItem(
                    line_number=1,
                    description="Resin",
                    taric_code="3904100025",
                    origin_country="Germany",
                    customs_value=100.0,
                    currency="EUR",
                    status=ItemStatus.SUCCESS,
                )
            ],
            matrix=_matrix(),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
        )
    )
    named_at = named.index('hx-get="/batch/flow/job-draft/sheet/origin/1"')
    named_cell = named[named_at : named_at + 140]
    assert ">DE<" in named_cell or ">DE</" in named_cell
    assert "Germany" not in named_cell


def test_draft_origin_cell_keeps_explicit_line_override_over_packet_default() -> None:
    """An explicit line origin must win over a selected packet default."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Resin",
        taric_code="3904100025",
        origin_country="JP",
        customs_value=100.0,
        currency="EUR",
        origin_override_records=[
            BatchReviewerOverrideRecord(
                override_id="origin-jp",
                field_path="origin_country",
                old_value="DE",
                new_value="JP",
                reason="flow_draft_manual_override",
            )
        ],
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
                    agreed_value="DE",
                    selected_value="DE",
                )
            ),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
            reviewed_values={"country.origin_country": "DE"},
        )
    )

    origin_at = html.index('hx-get="/batch/flow/job-draft/sheet/origin/1"')
    origin_cell = html[origin_at : origin_at + 160]
    assert ">JP<" in origin_cell or ">JP</" in origin_cell
    assert ">DE<" not in origin_cell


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
    assert "/batch/flow/job-pending/diffs" in en_html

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
    assert "OCR and analysis" not in html
    assert "The agent is working. You can watch each step." not in html
    assert html.count("Extracting facts and reconciling documents") < 4
    assert "flow-spinner" in html
    assert "flow-wait-status" in html
    assert "flow-extracted-card" in html
    assert html.count("flow-fact-row") >= 5
    assert "flow-btn-primary" not in html
    assert "To differences" not in html
    footer = html[html.rfind('class="flow-footer-bar"') :]
    assert "flow-spinner" not in footer
    assert "Gross weight" not in html
    assert "Core details" in html


def test_scan_finalizing_empty_facts_shows_core_skeletons() -> None:
    """Wait screen always shows five core rows and no invented specifics."""

    set_lang("en")
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="finalizing",
                job_id="scan-skel",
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
            )
        )
    )
    assert "flow-extracted-card" in html
    assert html.count("flow-fact-row") >= 8
    assert "Invoice number" in html
    assert "Invoice date" in html
    assert "Gross weight" not in html
    assert "Net weight" not in html
    assert "flow-btn-primary" not in html
    assert "disabled" not in html or "flow-type-select" in html


def test_humanize_fact_value_prefers_raw_invoice_date() -> None:
    """Parser date dicts and stringified dicts must show the printed date."""

    payload = {
        "raw_date": "09.02.2024",
        "parsed_date": "2024-02-09",
        "status": "parsed",
        "requires_confirmation": False,
    }
    assert humanize_fact_value(payload) == "09.02.2024"
    assert humanize_fact_value(str(payload)) == "09.02.2024"
    assert "raw_date" not in humanize_fact_value(str(payload))


def test_scan_wait_projects_bundle_facts_without_matrix() -> None:
    """Wait polling must fill core rows from valued declaration facts."""

    set_lang("en")
    facts = DeclarationFactBundle(
        invoice=InvoiceDeclarationFacts(
            invoice_number=DeclarationFact(
                key="invoice.invoice_number",
                category=DeclarationFactCategory.INVOICE,
                value="INV-08421",
                label="Invoice number",
            ),
            invoice_date=DeclarationFact(
                key="invoice.invoice_date",
                category=DeclarationFactCategory.INVOICE,
                value={
                    "raw_date": "09.02.2024",
                    "parsed_date": "2024-02-09",
                    "status": "parsed",
                    "requires_confirmation": False,
                },
                label="Invoice date",
            ),
        ),
        parties=PartyDeclarationFacts(
            seller=DeclarationFact(
                key="party.seller",
                category=DeclarationFactCategory.PARTY,
                value="Nordstahl GmbH",
                label="Seller",
            ),
            buyer=DeclarationFact(
                key="party.buyer",
                category=DeclarationFactCategory.PARTY,
                value="Balkan Trade EOOD",
                label="Buyer",
            ),
        ),
        countries=CountryDeclarationFacts(
            origin_country=DeclarationFact(
                key="country.origin_country",
                category=DeclarationFactCategory.COUNTRY,
                value="TR",
                label="Origin",
            ),
        ),
        packages=PackageDeclarationFacts(
            gross_weight=DeclarationFact(
                key="package.gross_weight",
                category=DeclarationFactCategory.PACKAGE,
                value="12800 kg",
                label="Gross weight",
            ),
        ),
    )
    job = SimpleNamespace(
        job_id="facts-wait",
        status=SimpleNamespace(value=JobStatus.PROCESSING.value),
        document_bundle=SimpleNamespace(documents=(), declaration_facts=facts),
        error=None,
    )
    view = build_scan_view(
        ocr_files=(("invoice.pdf", "completed", True),),
        job=job,
        matrix=None,
    )
    by_key = {key: value for key, _label, value in view.facts}
    assert view.phase == "finalizing"
    assert by_key["invoice.invoice_number"] == "INV-08421"
    assert by_key["invoice.invoice_date"] == "09.02.2024"
    assert by_key["party.seller"] == "Nordstahl GmbH"
    assert by_key["package.gross_weight"] == "12800 kg"
    html = to_xml(render_scan_list_panel(view))
    assert "INV-08421" in html
    assert "09.02.2024" in html
    assert "raw_date" not in html
    assert "5 facts extracted" in html or "6 facts extracted" in html


def test_scan_wait_overlays_bundle_onto_empty_matrix_fields() -> None:
    """Matrix labels stay; bundle values fill rows the checklist has not valued yet."""

    set_lang("en")
    facts = DeclarationFactBundle(
        invoice=InvoiceDeclarationFacts(
            invoice_number=DeclarationFact(
                key="invoice.invoice_number",
                category=DeclarationFactCategory.INVOICE,
                value="INV-08421",
            ),
        ),
    )
    matrix = _matrix(
        _field("invoice.invoice_number", ComparisonFieldStatus.MISSING, required=False),
        _field(
            "party.seller",
            ComparisonFieldStatus.MATCH,
            agreed_value="Nordstahl GmbH",
        ),
    )
    job = SimpleNamespace(
        job_id="facts-overlay",
        status=SimpleNamespace(value=JobStatus.PROCESSING.value),
        document_bundle=SimpleNamespace(documents=(), declaration_facts=facts),
        error=None,
    )
    view = build_scan_view(
        ocr_files=(("invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
    )
    by_key = {key: (label, value) for key, label, value in view.facts}
    assert by_key["invoice.invoice_number"][1] == "INV-08421"
    assert by_key["invoice.invoice_number"][0] == "Invoice Invoice_Number"
    assert by_key["party.seller"][1] == "Nordstahl GmbH"


def test_scan_wait_projects_preview_bundles_before_job_bundle() -> None:
    """OCR/finalization caches must fill the extracted panel before attach."""

    set_lang("en")
    facts = DeclarationFactBundle(
        invoice=InvoiceDeclarationFacts(
            invoice_number=DeclarationFact(
                key="invoice.invoice_number",
                category=DeclarationFactCategory.INVOICE,
                value="PAT2024000000118",
            ),
            invoice_date=DeclarationFact(
                key="invoice.invoice_date",
                category=DeclarationFactCategory.INVOICE,
                value={
                    "raw_date": "09.02.2024",
                    "parsed_date": "2024-02-09",
                    "status": "parsed",
                    "requires_confirmation": False,
                },
            ),
        ),
        parties=PartyDeclarationFacts(
            seller=DeclarationFact(
                key="party.seller",
                category=DeclarationFactCategory.PARTY,
                value="PLASMAR PLASTIK",
            ),
        ),
        packages=PackageDeclarationFacts(
            package_count=DeclarationFact(
                key="package.package_count",
                category=DeclarationFactCategory.PACKAGE,
                value="935",
            ),
        ),
    )
    job = SimpleNamespace(
        job_id="preview-wait",
        status=SimpleNamespace(value=JobStatus.PROCESSING.value),
        document_bundle=None,
        error=None,
    )
    view = build_scan_view(
        ocr_files=(("commercial_invoice.pdf", "completed", True),),
        job=job,
        matrix=None,
        preview_bundles=(SimpleNamespace(declaration_facts=facts),),
    )
    by_key = {key: value for key, _label, value in view.facts}
    assert view.phase == "finalizing"
    assert by_key["invoice.invoice_number"] == "PAT2024000000118"
    assert by_key["invoice.invoice_date"] == "09.02.2024"
    assert by_key["party.seller"] == "PLASMAR PLASTIK"
    assert by_key["package.package_count"] == "935"
    html = to_xml(render_scan_list_panel(view))
    assert "PAT2024000000118" in html
    assert "0 facts extracted" not in html


def test_scan_deciding_fills_core_and_weight_in_specifics() -> None:
    """Goods facts fill the core bucket; weight stays in specifics."""

    set_lang("en")
    facts = (
        ("invoice.invoice_number", "Invoice number", "INV-08421"),
        ("party.seller", "Consignor / Seller", "Nordstahl GmbH"),
        ("party.buyer", "Consignee / Buyer", "Balkan Trade EOOD"),
        ("country.origin_country", "Country of origin", "TR"),
        ("invoice.total_amount", "Invoice total", "42180.00 EUR"),
        ("package.gross_weight", "Gross weight", "12800 kg"),
    )
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="deciding",
                job_id="scan-goods",
                facts=facts,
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
            )
        )
    )
    core, specifics = split_scan_facts(facts)
    assert [row[0] for row in core] == [
        "invoice.invoice_number",
        "invoice.invoice_date",
        "party.seller",
        "party.buyer",
        "country.origin_country",
    ]
    assert core[0][2] == "INV-08421"
    assert core[1][2] == ""
    spec_keys = {key for key, _label, _value in specifics}
    assert spec_keys == {"invoice.total_amount", "package.gross_weight"}
    assert "INV-08421" in html
    assert "Nordstahl GmbH" in html
    assert "12800 kg" in html
    assert "6 facts extracted" in html
    assert "Shipment specifics" in html
    assert "flow-btn-primary" not in html
    core_html = html.split("Shipment specifics", 1)[0]
    specifics_html = html.split("Shipment specifics", 1)[1]
    assert "Gross weight" not in core_html
    assert "Gross weight" in specifics_html


def test_scan_services_facts_omit_blank_weight() -> None:
    """Services packets must not invent gross or net weight rows."""

    set_lang("en")
    facts = (
        ("invoice.total_amount", "Invoice total", "1800.00 EUR"),
        ("currency.transaction_currency", "Currency", "EUR"),
    )
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="deciding",
                job_id="scan-services",
                facts=facts,
                documents=(
                    ScanDocumentRow(
                        filename="service_invoice.pdf",
                        file_id=2,
                        status="done",
                        type_value="service_invoice",
                        type_label="Service invoice",
                    ),
                ),
                done_count=1,
                total_count=1,
            )
        )
    )
    assert "1800.00 EUR" in html
    assert "Gross weight" not in html
    assert "Net weight" not in html
    assert "2 facts extracted" in html


def test_scan_ready_diffs_reveals_continue() -> None:
    """When extraction is ready the existing Continue control appears enabled."""

    set_lang("en")
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="ready_diffs",
                job_id="scan-ready",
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
            )
        )
    )
    assert "To differences" in html
    assert 'hx-post="/batch/flow/scan-ready/scan/continue"' in html
    assert 'hx-target="#flow-root"' in html
    continue_btn = html.split("To differences", 1)[0]
    continue_btn = continue_btn[continue_btn.rfind("<button") :]
    assert " disabled" not in continue_btn
    assert 'hx-trigger="click"' in continue_btn
    assert 'hx-sync="#flow-scan-panel:abort"' in continue_btn
    assert 'hx-include="#flow-scan-panel select[name^=\'document_type_\']"' in continue_btn
    assert 'id="flow-scan-poller"' not in html
    assert "Documents classified" in html
    assert "flow-extracted-card" in html
    assert "flow-tip" not in html


def test_scan_view_includes_optional_invoice_number() -> None:
    """Invoice number is displayable even though the matrix field is optional."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "invoice.invoice_number",
            ComparisonFieldStatus.MATCH,
            required=False,
            agreed_value="INV-08421",
        ),
        _field(
            "party.buyer",
            ComparisonFieldStatus.MATCH,
            agreed_value="Buyer Ltd",
        ),
    )
    job = SimpleNamespace(
        job_id="inv-num",
        status=SimpleNamespace(value=JobStatus.PROCESSING.value),
        document_bundle=SimpleNamespace(documents=(), declaration_facts=None),
        error=None,
    )
    view = build_scan_view(
        ocr_files=(("commercial_invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
    )
    assert view.phase == "deciding"
    assert ("invoice.invoice_number", "Invoice Invoice_Number", "INV-08421") in view.facts


def test_scan_extracted_panel_uses_bulgarian_matrix_labels() -> None:
    """Extracted rows must use label_bg, not English field keys."""

    set_lang("bg")
    matrix = _matrix(
        _field(
            "party.seller",
            ComparisonFieldStatus.MATCH,
            agreed_value="Nordstahl GmbH",
        ),
        _field(
            "package.gross_weight",
            ComparisonFieldStatus.MATCH,
            agreed_value="12800 kg",
        ),
    )
    matrix.fields[0].label_bg = "Изпращач / Продавач"
    matrix.fields[0].label_en = "Consignor / Seller"
    matrix.fields[1].label_bg = "Бруто тегло"
    matrix.fields[1].label_en = "Gross weight"
    job = SimpleNamespace(
        job_id="bg-facts",
        status=SimpleNamespace(value=JobStatus.PROCESSING.value),
        document_bundle=SimpleNamespace(documents=(), declaration_facts=None),
        error=None,
    )
    view = build_scan_view(
        ocr_files=(("invoice.pdf", "completed", True),),
        job=job,
        matrix=matrix,
    )
    html = to_xml(render_scan_list_panel(view))
    assert ("party.seller", "Изпращач / Продавач", "Nordstahl GmbH") in view.facts
    assert "Изпращач / Продавач" in html
    assert "Бруто тегло" in html
    assert "party.seller" not in html
    assert "Consignor / Seller" not in html
    set_lang("en")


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
            (6, "custom_import_inv.pdf", "completed", False),
        ),
        job=None,
        matrix=None,
    )
    by_name = {row.filename: row for row in view.documents}
    assert by_name["CMR.pdf"].type_value == "cmr"
    assert by_name["packing_list.pdf"].type_value == "packing_list"
    assert by_name["commercial_invoice.pdf"].type_value == "commercial_invoice"
    assert by_name["certificat_origin.pdf"].type_value == "certificate_of_origin"
    assert by_name["custom_import_inv.pdf"].type_value == "service_invoice"
    assert by_name["scan-unknown.pdf"].type_value == "unknown"
    assert view.phase == "ready_types"
    html = to_xml(render_flow_scan_page(view))
    cmr_block = html.split("CMR.pdf", 1)[1].split("packing_list.pdf", 1)[0]
    assert "flow-type-select" in cmr_block
    assert 'value="cmr" selected' in cmr_block or 'selected value="cmr"' in cmr_block
    assert "/batch/flow/file/2/type" in cmr_block
    assert re.search(r"<select\b[^>]*\sdisabled(?:\s|=|>)", cmr_block) is None
    helper_block = html.split("custom_import_inv.pdf", 1)[1]
    assert "flow-type-select" in helper_block
    helper_select = helper_block.split("<select", 1)[1].split("</select>", 1)[0]
    assert (
        'value="service_invoice" selected' in helper_select
        or 'selected value="service_invoice"' in helper_select
    )
    unknown_block = html.split("scan-unknown.pdf", 1)[1].split("certificat_origin.pdf", 1)[0]
    assert "flow-type-select" in unknown_block
    unknown_select = unknown_block.split("<select", 1)[1].split("</select>", 1)[0]
    assert 'value="unknown" selected' in unknown_select or 'selected value="unknown"' in unknown_select
    assert "Classifying" not in unknown_block
    assert "OCR and analysis" not in unknown_block
    continue_btn = html.split("Continue", 1)[0]
    continue_btn = continue_btn[continue_btn.rfind("<button") :]
    assert 'hx-post="/batch/flow/scan/confirm"' in continue_btn
    assert " disabled" not in continue_btn
    assert 'disabled="True"' not in continue_btn
    assert "document_type_" in continue_btn


def test_scan_filename_hints_cover_health_insurance_analysis_quality_and_noa() -> None:
    """Packet filenames that OCR already knows must not fall through to Undetermined."""

    set_lang("en")
    view = build_scan_view(
        ocr_files=(
            (1, "HEALTH CERTIFICATE.pdf", "completed", False),
            (2, "INSURANCE.pdf", "completed", False),
            (3, "CERTIFICATE OF ANALYSIS.pdf", "completed", False),
            (4, "CERTIFICATE OF QUALITY.pdf", "completed", False),
            (5, "NOA-TOMRIZ PHO ACID 25MT.pdf", "completed", False),
            (6, "NOTICE OF ARRIVAL.pdf", "completed", False),
        ),
        job=None,
        matrix=None,
    )
    by_name = {row.filename: row for row in view.documents}
    assert by_name["HEALTH CERTIFICATE.pdf"].type_value == "health_certificate"
    assert by_name["INSURANCE.pdf"].type_value == "insurance_certificate"
    assert by_name["CERTIFICATE OF ANALYSIS.pdf"].type_value == "certificate_of_analysis"
    assert by_name["CERTIFICATE OF QUALITY.pdf"].type_value == "certificate_of_quality"
    assert by_name["NOA-TOMRIZ PHO ACID 25MT.pdf"].type_value == "notice_of_arrival"
    assert by_name["NOTICE OF ARRIVAL.pdf"].type_value == "notice_of_arrival"
    html = to_xml(render_flow_scan_page(view))
    assert 'name="document_type_1"' in html
    assert 'name="document_type_2"' in html
    assert 'hx-include="this"' in html
    assert 'autocomplete="off"' in html
    assert not re.search(r'name="document_type"(?!_)', html)


def test_seed_scan_file_types_prefers_triage_over_filename_hints() -> None:
    """OCR triage seeds Scan before filename tokens, and reviewer overlay still wins."""

    seeded = _seed_scan_file_types(
        {},
        ((1, "commercial_invoice.pdf", "completed", False),),
        triage_types={1: "insurance_certificate"},
    )
    assert seeded[1] == "insurance_certificate"

    reviewer_session = {"flow_scan_file_types": {"1": "other"}}
    seeded_overlay = _seed_scan_file_types(
        reviewer_session,
        ((1, "INSURANCE.pdf", "completed", False),),
        triage_types={1: "insurance_certificate"},
        review_state_types={1: "other"},
    )
    assert seeded_overlay[1] == "other"


def test_cached_scan_triage_types_majority_skips_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scan reads majority OCR-triage types without importing cache internals."""

    import app.main as app_main

    cache: dict[int, object] = {
        8: SimpleNamespace(
            groups=(
                SimpleNamespace(document_type=SimpleNamespace(value="insurance_certificate")),
                SimpleNamespace(document_type=SimpleNamespace(value="unknown")),
            )
        ),
        9: SimpleNamespace(
            groups=(SimpleNamespace(document_type=SimpleNamespace(value="unknown")),)
        ),
    }
    monkeypatch.setattr(app_main, "_triage_cache", cache)
    assert app_main.cached_scan_triage_types((8, 9)) == {8: "insurance_certificate"}


def test_scan_type_save_blocks_overlapping_choices_until_panel_swap() -> None:
    """A pending full-panel save must not let another row make a dropped edit."""
    from bs4 import BeautifulSoup

    view = ScanView(phase="ready_types", documents=tuple(
        ScanDocumentRow(filename=f"unknown-{i}.pdf", file_id=i, status="done",
                        type_value="unknown", is_unknown=True)
        for i in range(1, 5)), done_count=4, total_count=4)
    html = BeautifulSoup(to_xml(render_scan_list_panel(view)), "html.parser")
    for select in html.select("select"):
        assert select.get("hx-disabled-elt") == "#flow-scan-panel select, #flow-scan-panel button"


def test_type_post_never_borrows_another_files_only_value() -> None:
    """Even one populated neighbor field cannot identify the requested row."""
    from starlette.datastructures import FormData

    form = FormData({"document_type_2": "other"})
    assert _posted_scan_document_type(form, file_id=7) == ""
    assert _posted_scan_document_type(form, document_id="doc-7") == ""


def test_posted_scan_document_type_reads_unique_field_not_first_wins() -> None:
    """A multi-row POST must apply only the triggering file's unique field."""

    from starlette.datastructures import FormData

    form = FormData(
        [
            ("document_type", "commercial_invoice"),
            ("document_type_1", "commercial_invoice"),
            ("document_type_2", "health_certificate"),
            ("document_type_7", "other"),
            ("document_type_9", "certificate_of_origin"),
        ]
    )
    assert _posted_scan_document_type(form, file_id=7) == "other"
    assert _posted_scan_document_type(form, file_id=2) == "health_certificate"
    legacy = FormData([("document_type", "inspection_certificate")])
    assert _posted_scan_document_type(legacy, file_id=4) == "inspection_certificate"
    assert scan_type_field_name(file_id=7) == "document_type_7"


def test_scan_type_select_waits_for_classification() -> None:
    """OCR-complete rows show a type dropdown and do not default to commercial invoice."""

    set_lang("en")
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="ocr",
                job_id="",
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
    assert "flow-type-select" in cmr_block
    assert "/batch/flow/file/1/type" in cmr_block
    assert "Classifying" not in cmr_block
    assert "OCR and analysis" not in cmr_block
    cmr_select = cmr_block.split("<select", 1)[1].split("</select>", 1)[0]
    assert 'value="commercial_invoice" selected' not in cmr_select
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
    assert "Търговска фактура" not in bg_html.split("CMR.pdf", 1)[1].split("<select", 1)[0]
    assert "flow-type-select" in bg_html
    assert "Класифициране" not in bg_html
    assert "OCR и анализ" not in bg_html


def test_type_select_uses_one_custom_chevron_and_scan_does_not_stretch() -> None:
    """Native + Pico chevrons stacked; Scan used to fill leftover viewport."""

    assert "appearance: none" in FLOW_CSS
    assert "appearance: auto" not in FLOW_CSS
    assert FLOW_CSS.count("background-image: url(") == 1
    assert "padding-inline-end: 22px !important" in FLOW_CSS
    assert (
        ".flow-footer-bar { position: sticky; bottom: 0; flex: 0 0 auto;"
        in FLOW_CSS
    )
    assert "html:has(#flow-root)" in FLOW_CSS
    assert "main:has(#flow-root)" in FLOW_CSS
    assert "min-height: 0 !important" in FLOW_CSS
    assert ".flow-pending { min-height: 0;" in FLOW_CSS
    assert "calc(100vh - 220px)" not in FLOW_CSS
    assert "flex: none !important" not in FLOW_CSS
    assert "padding: 8px 24px" in FLOW_CSS
    assert ".flow-footer-bar .flow-btn" in FLOW_CSS
    assert "min-height: 40px" in FLOW_CSS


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
    assert view.phase == "ready_draft"
    assert view.reextracting is True
    assert view.terminal is False
    html = to_xml(render_scan_list_panel(view))
    assert "Documents classified" in html
    assert "The agent is reading the packet" not in html
    assert "Extracting facts and reconciling documents" not in html
    assert "/batch/flow/scan/list?job_id=reextract-keep-ui" in html
    continue_btn = html.split("To differences", 1)[0]
    continue_btn = continue_btn[continue_btn.rfind("<button") :]
    assert " disabled" in continue_btn or 'disabled="True"' in continue_btn


def test_diffs_to_draft_defers_missing_origin() -> None:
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
    assert " disabled" not in waiting_button
    assert 'hx-post="/batch/flow/job-origin/proceed"' in waiting_button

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
    assert 'hx-post="/batch/flow/job-origin/proceed"' in ready_button
    assert 'hx-trigger="click"' in ready_button
    assert "Origin is saved for the draft." in ready


def test_diffs_to_draft_defers_unknown_document_role() -> None:
    """To-draft stays disabled until ignore/support is chosen for unknown files."""

    set_lang("en")
    matrix = _matrix(
        _field(
            "country.origin_country",
            ComparisonFieldStatus.MATCH,
            agreed_value="DE",
        ),
    )
    pending = to_xml(
        render_flow_diffs_page(
            "job-unknown-role",
            matrix,
            (UnknownDocumentCard(document_id="doc-unk", filename="scan.pdf"),),
        )
    )
    waiting_button = pending.split("To the draft", 1)[0]
    waiting_button = waiting_button[waiting_button.rfind("<button") :]
    assert " disabled" not in waiting_button
    assert 'hx-post="/batch/flow/job-unknown-role/proceed"' in waiting_button
    assert 'name="unknown-doc-unk"' not in pending

    chosen = to_xml(
        render_flow_diffs_page(
            "job-unknown-role",
            matrix,
            (
                UnknownDocumentCard(
                    document_id="doc-unk",
                    filename="scan.pdf",
                    chosen_role="ignore",
                ),
            ),
        )
    )
    ready_button = chosen.split("To the draft", 1)[0]
    ready_button = ready_button[ready_button.rfind("<button") :]
    assert " disabled" not in ready_button
    assert 'disabled="True"' not in ready_button
    assert 'hx-post="/batch/flow/job-unknown-role/proceed"' in ready_button
    assert 'hx-trigger="click"' in ready_button


def test_diffs_missing_seller_buyer_do_not_block_draft() -> None:
    """Missing consignor/consignee cards stay visible but must not block To-draft."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_page(
            "job-parties",
            _matrix(
                _field("party.seller", ComparisonFieldStatus.MISSING, required=True),
                _field("party.buyer", ComparisonFieldStatus.MISSING, required=True),
                _field(
                    "country.origin_country",
                    ComparisonFieldStatus.MATCH,
                    agreed_value="TR",
                ),
            ),
        )
    )

    assert "Party Seller was not extracted" not in html
    assert "Party Buyer was not extracted" not in html
    assert "Open draft" in html
    to_draft = html.split("To the draft", 1)[0]
    to_draft = to_draft[to_draft.rfind("<button") :]
    assert " disabled" not in to_draft
    assert 'disabled="True"' not in to_draft
    assert 'hx-post="/batch/flow/job-parties/proceed"' in to_draft


def test_diffs_missing_origin_and_parties_are_draft_repairs() -> None:
    """Origin still needs an ISO code even when seller/buyer can wait for the draft."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_page(
            "job-origin-block",
            _matrix(
                _field("party.seller", ComparisonFieldStatus.MISSING, required=True),
                _field(
                    "country.origin_country",
                    ComparisonFieldStatus.MISSING,
                    required=True,
                ),
            ),
        )
    )

    to_draft = html.split("To the draft", 1)[0]
    to_draft = to_draft[to_draft.rfind("<button") :]
    assert " disabled" not in to_draft
    assert 'hx-post="/batch/flow/job-origin-block/proceed"' in to_draft


def test_flow_visible_diffs_resolved_defers_missing_seller_buyer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The proceed gate must use the same seller/buyer deferral as the footer."""

    matrix = _matrix(
        _field("party.seller", ComparisonFieldStatus.MISSING, required=True),
        _field("party.buyer", ComparisonFieldStatus.MISSING, required=True),
        _field(
            "package.net_weight",
            ComparisonFieldStatus.MISMATCH,
            selected_value="52900.00 KGS",
        ),
    )
    monkeypatch.setattr(
        "app.routes.batch_flow_resolution.comparison_matrix_for_job",
        lambda _job: matrix,
    )
    assert flow_visible_diffs_resolved(SimpleNamespace()) is True

    blocked = _matrix(
        _field("party.seller", ComparisonFieldStatus.MISSING, required=True),
        _field("country.origin_country", ComparisonFieldStatus.MISSING, required=True),
    )
    monkeypatch.setattr(
        "app.routes.batch_flow_resolution.comparison_matrix_for_job",
        lambda _job: blocked,
    )
    assert flow_visible_diffs_resolved(SimpleNamespace()) is True


def test_diffs_optional_missing_weights_do_not_block_draft() -> None:
    """Optional kg/colli cards stay off diffs when they are not required."""

    set_lang("en")
    html = to_xml(
        render_flow_diffs_page(
            "job-pcs",
            _matrix(
                _field(
                    "package.gross_weight",
                    ComparisonFieldStatus.MISSING,
                    required=False,
                ),
                _field(
                    "package.net_weight",
                    ComparisonFieldStatus.MISSING,
                    required=False,
                ),
                _field(
                    "package.package_count",
                    ComparisonFieldStatus.MISSING,
                    required=False,
                ),
                _field(
                    "country.origin_country",
                    ComparisonFieldStatus.MATCH,
                    agreed_value="DE",
                ),
            ),
        )
    )

    assert "Gross weight was not extracted" not in html
    assert "Packages was not extracted" not in html
    assert "Net weight was not extracted" not in html
    assert "was not extracted" not in html
    to_draft = html.split("To the draft", 1)[0]
    to_draft = to_draft[to_draft.rfind("<button") :]
    assert " disabled" not in to_draft
    assert 'disabled="True"' not in to_draft
    assert "continue with flags" not in html.lower()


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
    assert 'id="flow-source-review"' in html
    assert 'hx-get="/batch/flow/flow-approve-1/draft/body"' in html
    assert "highlighted packet inconsistency" not in html


def test_htmx_redirect_is_204_without_swap_body() -> None:
    """Empty 200 + HX-Redirect wipes HTMX targets; 204 does not."""

    response = _htmx_redirect("/batch/flow/job-1/draft")
    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/batch/flow/job-1/draft"
    assert not response.body
    scan_redirect = _scan_continue_redirect({}, "job-9", "diffs")
    assert scan_redirect.status_code == 204
    assert scan_redirect.headers["HX-Redirect"] == "/batch/flow/job-9/diffs"


def test_scan_continue_skips_diffs_when_no_meaningful_questions(monkeypatch) -> None:
    """Leaving Analysis must swap Diffs into #flow-root, not blank the panel."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    set_lang("en")
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-scan-to-diffs",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
    )
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/scan/continue",
            data={"next": "diffs"},
        )
        full_page = client.get(f"/batch/flow/{job.job_id}/diffs")

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert response.headers["HX-Retarget"] == "#flow-root"
    assert response.headers["HX-Reswap"] == "outerHTML"
    assert response.headers["HX-Reselect"] == "unset"
    assert response.headers["HX-Push-Url"] == f"/batch/flow/{job.job_id}/draft"
    assert 'id="flow-root"' in response.text
    assert 'id="flow-draft-body"' in response.text
    assert 'id="flow-source-review"' in response.text
    assert "flow-btn-primary" in response.text
    assert full_page.status_code == 200
    assert 'id="flow-diffs-body"' in full_page.text


def test_scan_continue_missing_job_does_not_swap_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A leftover Continue for an unknown job must 204 instead of wiping Diffs."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    monkeypatch.setattr(app_main, "batch_processor", BatchProcessor())
    set_lang("en")
    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/a0b397cf-bc36-58bd-94c0-1ffe77cb64fe/scan/continue",
            data={"next": "diffs"},
        )

    assert response.status_code == 204
    assert not (response.text or "").strip()
    assert "Job not found" not in (response.text or "")


def test_scan_continue_ignored_when_browser_is_already_on_diffs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answering a Diffs radio must not let a queued Analysis Continue navigate."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    set_lang("en")
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-stay-on-diffs",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
    )
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/scan/continue",
            data={"next": "diffs"},
            headers={
                "HX-Current-URL": f"http://testserver/batch/flow/{job.job_id}/diffs",
            },
        )

    assert response.status_code == 204
    assert "flow-root" not in (response.text or "")
    assert "Job not found" not in (response.text or "")


def test_proceed_missing_job_does_not_swap_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disabled-then-stale To-the-draft must not replace Diffs with 404 text."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    monkeypatch.setattr(app_main, "batch_processor", BatchProcessor())
    set_lang("en")
    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/missing-job/proceed",
            data={"mode": "resolve"},
        )

    assert response.status_code == 204
    assert not (response.text or "").strip()


def test_scan_view_does_not_auto_start_finalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OCR completion must wait for type confirmation before extraction."""

    import app.main as app_main

    files = [
        {"id": 11, "filename": "commercial_invoice.pdf", "is_primary": True},
        {"id": 12, "filename": "CMR.pdf", "is_primary": False},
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
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "_launch_confirmed_batch_finalization", launched.append)
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._ocr_file_states",
        lambda _appmain, _files: (
            (11, "commercial_invoice.pdf", "completed", True),
            (12, "CMR.pdf", "completed", False),
        ),
    )

    view = _scan_view({"session_id": "sess-1"})

    assert launched == []
    assert view.phase == "ready_types"
    assert scan_completed_files_have_types(view) is True


def test_ready_types_enables_continue_when_every_file_has_a_type() -> None:
    """Hinted OCR-complete packets can confirm types without waiting for extract."""

    set_lang("en")
    view = build_scan_view(
        ocr_files=(
            (1, "commercial_invoice.pdf", "completed", True),
            (2, "CMR.pdf", "completed", False),
        ),
        job=None,
        matrix=None,
    )
    assert view.phase == "ready_types"
    assert scan_completed_files_have_types(view) is True
    html = to_xml(render_flow_scan_page(view))
    assert 'hx-post="/batch/flow/scan/confirm"' in html
    continue_btn = html.split("Continue", 1)[0]
    continue_btn = continue_btn[continue_btn.rfind("<button") :]
    assert " disabled" not in continue_btn
    assert 'disabled="True"' not in continue_btn
    assert 'hx-sync="#flow-scan-panel:abort"' in continue_btn
    assert "/batch/flow/file/1/type" in html
    assert "Extracting facts and reconciling documents" not in html


def test_file_type_override_is_selected_before_job_exists() -> None:
    """Reviewer type picks persist on Scan before packet finalization starts."""

    set_lang("en")
    view = build_scan_view(
        ocr_files=((3, "misc.pdf", "completed", False),),
        job=None,
        matrix=None,
        file_type_overrides={3: "inspection_certificate"},
    )
    assert view.phase == "ready_types"
    assert view.documents[0].type_value == "inspection_certificate"
    html = to_xml(render_flow_scan_page(view))
    select = html.split("misc.pdf", 1)[1].split("</select>", 1)[0]
    assert (
        'value="inspection_certificate" selected' in select
        or 'selected value="inspection_certificate"' in select
    )
    assert "/batch/flow/file/3/type" in html
    assert 'hx-post="/batch/flow/scan/confirm"' in html


def test_scan_view_uses_durable_review_type_while_finalization_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loading Scan view should not flash stale unknown labels."""

    import app.main as app_main

    set_lang("en")
    files = [
        {
            "id": 4,
            "filename": "declaration_temp_storage.pdf",
            "is_primary": False,
            "review_state_json": '{"field_document_type": "other"}',
        }
    ]
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "cached_scan_triage_types", lambda _file_ids: {})
    monkeypatch.setattr(app_main, "cached_scan_preview_bundles", lambda _file_ids, _job_id: {})
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._ocr_file_states",
        lambda _appmain, _files: (
            (4, "declaration_temp_storage.pdf", "completed", False),
        ),
    )

    session = {"session_id": "sess-1", "flow_job_id": "reserved-job"}
    view = _scan_view(session)

    assert view.documents[0].type_value == "other"
    assert session["flow_scan_file_types"] == {"4": "other"}


def test_scan_confirm_starts_finalization(monkeypatch: pytest.MonkeyPatch) -> None:
    """Continue on ready_types launches packet finalization and shows the spinner."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    set_lang("en")
    ready = ScanView(
        phase="ready_types",
        documents=(
            ScanDocumentRow(
                filename="commercial_invoice.pdf",
                file_id=1,
                status="done",
                type_value="commercial_invoice",
                type_label="Commercial invoice",
            ),
        ),
        done_count=1,
        total_count=1,
    )
    calls = {"n": 0}

    def fake_scan_view(session, error_message: str = "") -> ScanView:
        calls["n"] += 1
        if calls["n"] == 1:
            return ready
        return ScanView(
            phase="finalizing",
            job_id="job-new",
            documents=ready.documents,
            done_count=1,
            total_count=1,
        )

    started: list[str] = []

    def fake_start(_appmain, session, _files):
        started.append("job-new")
        session["flow_job_id"] = "job-new"
        return "job-new"

    monkeypatch.setattr(flow_routes, "_scan_view", fake_scan_view)
    monkeypatch.setattr(flow_routes, "_auto_confirm_and_start", fake_start)

    with TestClient(app_main.app) as client:
        response = client.post("/batch/flow/scan/confirm")

    assert started == ["job-new"]
    assert response.status_code == 200
    assert 'id="flow-scan-panel"' in response.text
    assert 'hx-get="/batch/flow/scan/list?job_id=job-new"' in response.text
    assert "flow-spinner" in response.text


def test_scan_confirm_button_aborts_in_flight_panel_poll() -> None:
    """Confirm must cancel a stale /scan/list swap so types cannot flash back."""

    set_lang("en")
    html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="ready_types",
                documents=(
                    ScanDocumentRow(
                        filename="commercial_invoice.pdf",
                        file_id=1,
                        status="done",
                        type_value="commercial_invoice",
                        type_label="Commercial invoice",
                    ),
                ),
                done_count=1,
                total_count=1,
            )
        )
    )
    idx = html.find('hx-post="/batch/flow/scan/confirm"')
    assert idx != -1
    start = html.rfind("<button", 0, idx)
    end = html.find(">", idx)
    confirm = html[start:end]
    assert 'hx-sync="#flow-scan-panel:abort"' in confirm
    assert 'hx-include="#flow-scan-panel select[name^=\'document_type_\']"' in confirm
    assert 'hx-select="#flow-scan-panel"' not in confirm
    assert 'hx-target="#flow-scan-panel"' in confirm
    assert 'hx-select="#flow-scan-panel"' not in html


@pytest.mark.parametrize("document_type", ("other", "inspection_certificate"))
def test_scan_confirm_accepts_posted_type_overrides_before_job_exists(
    monkeypatch: pytest.MonkeyPatch,
    document_type: str,
) -> None:
    """Confirm uses visible Scan selects even if the row autosave has not landed."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    def fake_scan_view(session, error_message: str = "") -> ScanView:
        if session.get("flow_job_id"):
            return ScanView(
                phase="finalizing",
                job_id="job-new",
                documents=(),
                done_count=1,
                total_count=1,
            )
        overlay = str((session.get("flow_scan_file_types") or {}).get("4") or "")
        return ScanView(
            phase="ready_types",
            documents=(
                ScanDocumentRow(
                    filename="misc.pdf",
                    file_id=4,
                    status="done",
                    type_value=overlay or "unknown",
                    type_label=overlay or "Unknown",
                    is_unknown=not bool(overlay),
                ),
            ),
            done_count=1,
            total_count=1,
            error_message=error_message,
        )

    started: list[str] = []

    def fake_start(_appmain, session, _files):
        started.append(str((session.get("flow_scan_file_types") or {}).get("4") or ""))
        session["flow_job_id"] = "job-new"
        return "job-new"

    monkeypatch.setattr(flow_routes, "_scan_view", fake_scan_view)
    monkeypatch.setattr(flow_routes, "_auto_confirm_and_start", fake_start)
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: [])

    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/scan/confirm",
            data={"document_type_4": document_type},
        )

    assert started == [document_type]
    assert response.status_code == 200
    assert 'hx-get="/batch/flow/scan/list?job_id=job-new"' in response.text
    assert "flow-spinner" in response.text


def test_scan_confirm_rejects_unknown_posted_type_before_job_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown remains a placeholder and cannot pass the Scan type gate."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    def fake_scan_view(session, error_message: str = "") -> ScanView:
        overlay = str((session.get("flow_scan_file_types") or {}).get("4") or "")
        return ScanView(
            phase="ready_types",
            documents=(
                ScanDocumentRow(
                    filename="misc.pdf",
                    file_id=4,
                    status="done",
                    type_value=overlay or "unknown",
                    type_label=overlay or "Unknown",
                    is_unknown=True,
                ),
            ),
            done_count=1,
            total_count=1,
            error_message=error_message,
        )

    started: list[str] = []

    monkeypatch.setattr(flow_routes, "_scan_view", fake_scan_view)
    monkeypatch.setattr(flow_routes, "_auto_confirm_and_start", lambda *_args: started.append("job"))
    set_lang("en")

    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/scan/confirm",
            data={"document_type_4": "unknown"},
        )

    assert started == []
    assert response.status_code == 200
    assert 'hx-get="/batch/flow/scan/list?job_id=' not in response.text
    assert "flow-spinner" not in response.text
    assert 'hx-post="/batch/flow/scan/confirm"' in response.text
    assert (
        "Assign a type to every readable file before continuing." in response.text
        or "Задайте вид на всеки четим файл преди да продължите." in response.text
    )


def test_scan_confirm_rejects_invalid_posted_type_before_job_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm rejects tampered Scan type values before starting finalization."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    def fake_scan_view(session, error_message: str = "") -> ScanView:
        overlay = str((session.get("flow_scan_file_types") or {}).get("4") or "")
        return ScanView(
            phase="ready_types",
            documents=(
                ScanDocumentRow(
                    filename="misc.pdf",
                    file_id=4,
                    status="done",
                    type_value=overlay or "unknown",
                    type_label=overlay or "Unknown",
                    is_unknown=True,
                ),
            ),
            done_count=1,
            total_count=1,
            error_message=error_message,
        )

    started: list[str] = []

    monkeypatch.setattr(flow_routes, "_scan_view", fake_scan_view)
    monkeypatch.setattr(flow_routes, "_auto_confirm_and_start", lambda *_args: started.append("job"))
    set_lang("en")

    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/scan/confirm",
            data={"document_type_4": "not_supported"},
        )

    assert started == []
    assert response.status_code == 200
    assert 'hx-get="/batch/flow/scan/list?job_id=' not in response.text
    assert "flow-spinner" not in response.text
    assert (
        "Unsupported document type." in response.text
        or "Неподдържан вид документ." in response.text
    )


def test_scan_poll_replaces_overlapping_list_requests() -> None:
    """OCR and wait polls must drop an older /scan/list before it can overwrite."""

    set_lang("en")
    ocr_html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="ocr",
                documents=(
                    ScanDocumentRow(
                        filename="commercial_invoice.pdf",
                        file_id=1,
                        status="scanning",
                    ),
                ),
                done_count=0,
                total_count=1,
            )
        )
    )
    wait_html = to_xml(
        render_scan_list_panel(
            ScanView(
                phase="finalizing",
                job_id="job-wait",
                documents=(
                    ScanDocumentRow(
                        filename="commercial_invoice.pdf",
                        file_id=1,
                        status="done",
                        type_value="commercial_invoice",
                    ),
                ),
                done_count=1,
                total_count=1,
            )
        )
    )
    assert 'id="flow-scan-poller"' in ocr_html
    poller_idx = ocr_html.find('id="flow-scan-poller"')
    poller_open = ocr_html[
        ocr_html.rfind("<", 0, poller_idx) : ocr_html.find(">", poller_idx) + 1
    ]
    assert 'hx-get="/batch/flow/scan/list"' in poller_open
    assert 'hx-trigger="every 1.2s"' in poller_open
    assert 'hx-sync="this:replace"' in poller_open
    panel_idx = ocr_html.find('id="flow-scan-panel"')
    panel_open = ocr_html[
        ocr_html.rfind("<", 0, panel_idx) : ocr_html.find(">", panel_idx) + 1
    ]
    assert 'hx-trigger="every 1.2s"' not in panel_open
    assert "hx-disinherit" in panel_open
    assert 'hx-get="/batch/flow/scan/list?job_id=job-wait"' in wait_html
    assert 'hx-sync="this:replace"' in wait_html
    assert 'id="flow-scan-poller"' in wait_html


def test_reserved_job_id_stays_on_wait_when_job_object_is_missing() -> None:
    """A session job id must keep Scan on wait instead of flashing type confirm."""

    set_lang("en")
    view = build_scan_view(
        ocr_files=((1, "commercial_invoice.pdf", "completed", True),),
        job=None,
        matrix=None,
        reserved_job_id="job-reserved",
    )
    assert view.phase == "finalizing"
    assert view.job_id == "job-reserved"
    assert view.terminal is False
    html = to_xml(render_scan_list_panel(view))
    assert "Extracting shipment facts" in html
    assert "Documents classified" not in html
    assert 'hx-post="/batch/flow/scan/confirm"' not in html
    assert 'hx-get="/batch/flow/scan/list?job_id=job-reserved"' in html
    assert "flow-spinner" in html


def test_scan_view_keeps_wait_when_reserved_job_lookup_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Polling after Confirm must not return the types screen if the job is not visible yet."""

    import app.main as app_main

    files = [{"id": 11, "filename": "commercial_invoice.pdf", "is_primary": True}]
    completed = app_main.OcrExecutionStatus.COMPLETED
    monkeypatch.setattr(
        app_main,
        "_ocr_execution_state",
        {11: SimpleNamespace(status=completed)},
    )
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._ocr_file_states",
        lambda _appmain, _files: (
            (11, "commercial_invoice.pdf", "completed", True),
        ),
    )
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._flow_job",
        lambda _session, _job_id: None,
    )

    view = _scan_view({"session_id": "sess-1", "flow_job_id": "job-ghost"})

    assert view.phase == "finalizing"
    assert view.job_id == "job-ghost"


def test_scan_list_poll_query_keeps_wait_when_session_lost_job_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wait polls carry job_id so a dropped session key cannot restore type confirm."""

    import app.main as app_main
    from starlette.testclient import TestClient

    set_lang("en")
    files = [{"id": 11, "filename": "commercial_invoice.pdf", "is_primary": True}]
    completed = app_main.OcrExecutionStatus.COMPLETED
    monkeypatch.setattr(
        app_main,
        "_ocr_execution_state",
        {11: SimpleNamespace(status=completed)},
    )
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._ocr_file_states",
        lambda _appmain, _files: (
            (11, "commercial_invoice.pdf", "completed", True),
        ),
    )
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._flow_job",
        lambda _session, _job_id: None,
    )

    with TestClient(app_main.app) as client:
        types_response = client.get(
            "/batch/flow/scan/list",
            headers={"HX-Request": "true"},
        )
    with TestClient(app_main.app) as client:
        wait_response = client.get(
            "/batch/flow/scan/list?job_id=job-ghost",
            headers={"HX-Request": "true"},
        )

    assert types_response.status_code == 200
    assert 'hx-post="/batch/flow/scan/confirm"' in types_response.text
    assert "flow-spinner" not in types_response.text
    assert wait_response.status_code == 200
    assert "flow-spinner" in wait_response.text
    assert 'hx-post="/batch/flow/scan/confirm"' not in wait_response.text
    assert "flow-wait-grid" in wait_response.text


@pytest.mark.parametrize(
    ("phase", "next_step"),
    (
        ("ready_draft", "draft"),
        ("ready_diffs", "diffs"),
    ),
)
def test_scan_list_stays_on_scan_when_packet_is_ready(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    next_step: str,
) -> None:
    """Polling Scan must wait for Continue instead of opening Draft or Diffs."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    monkeypatch.setattr(
        flow_routes,
        "_scan_view",
        lambda session, **_kwargs: ScanView(phase=phase, job_id="job-9"),
    )
    with TestClient(app_main.app) as client:
        response = client.get("/batch/flow/scan/list")

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert 'id="flow-scan-panel"' in response.text
    assert 'hx-post="/batch/flow/job-9/scan/continue"' in response.text
    assert f'"next": "{next_step}"' in response.text
    assert 'hx-get="/batch/flow/scan/list"' not in response.text
    assert 'id="flow-diffs-body"' not in response.text
    assert response.headers.get("HX-Push-Url") == "false"


def test_scan_list_reextract_done_stays_on_analysis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finishing a type re-extract must not open Diffs until Continue is clicked."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    monkeypatch.setattr(
        flow_routes,
        "_scan_view",
        lambda session, **_kwargs: ScanView(phase="ready_diffs", job_id="job-9"),
    )
    flow_routes._scan_reextract_state["job-9"] = {"status": "done", "next": "diffs"}
    try:
        with TestClient(app_main.app) as client:
            response = client.get("/batch/flow/scan/list?job_id=job-9")
    finally:
        flow_routes._scan_reextract_state.pop("job-9", None)

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert response.headers.get("HX-Push-Url") == "false"
    assert response.headers.get("HX-Retarget") == "#flow-scan-panel"
    assert 'id="flow-scan-panel"' in response.text
    assert 'id="flow-diffs-body"' not in response.text
    assert 'hx-post="/batch/flow/job-9/scan/continue"' in response.text
    assert "job-9" not in flow_routes._scan_reextract_state


def test_scan_confirm_ready_packet_stays_on_analysis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm after analysis is done must not jump to Diffs or Draft."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    monkeypatch.setattr(
        flow_routes,
        "_scan_view",
        lambda session, **_kwargs: ScanView(phase="ready_diffs", job_id="job-9"),
    )
    with TestClient(app_main.app) as client:
        response = client.post("/batch/flow/scan/confirm")

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert response.headers.get("HX-Push-Url") == "false"
    assert 'id="flow-scan-panel"' in response.text
    assert 'id="flow-diffs-body"' not in response.text
    assert 'hx-post="/batch/flow/job-9/scan/continue"' in response.text


def test_draft_body_parks_when_packet_was_never_approved() -> None:
    """Landing on Draft without Continue must stop the spinner and offer a way back."""

    set_lang("en")
    job = BatchJob(
        job_id="park-draft-1",
        owner_id="owner-1",
        status=JobStatus.AWAITING_REVIEW,
    )
    html = to_xml(_draft_body({}, job))
    assert "flow-spinner" not in html
    assert 'hx-get="/batch/flow/park-draft-1/draft/body"' not in html
    assert "The packet needs review before classification can continue." in html
    assert "Go back to analysis and continue when you are ready." in html
    assert 'href="/batch/flow/scan"' in html
    assert "Back to analysis" in html


def test_draft_body_polls_after_approval_while_blocked_before_decision() -> None:
    """An explicitly approved packet polls while its source rows stay visible."""

    set_lang("en")
    fixture = build_happy_path_golden_packet()
    ledger, command_log = initialize_packet_review_state(
        packet_id="park-draft-2",
        owner_id="owner-1",
        bundle=fixture.document_bundle,
    )
    job = BatchJob(
        job_id="park-draft-2",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    assert (
        approve_packet_after_flow_diffs(
            job,
            actor_id="reviewer-1",
            reason="flow_proceed",
        )
        is True
    )
    html = to_xml(_draft_body({"flow_diffs_jobs": ["park-draft-2"]}, job))
    assert 'id="flow-source-review"' in html
    assert 'id="flow-draft-body"' in html
    assert 'hx-get="/batch/flow/park-draft-2/draft/body"' in html
    assert "The packet needs review before classification can continue." not in html
    assert "Back to analysis" not in html


def test_scan_type_choices_survive_missing_cookie_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    """A later request must recover previous picks from the owned upload rows."""
    import json
    import app.main as app_main
    from starlette.testclient import TestClient
    from app.pages.batch_flow import routes as flow_routes

    files = [
        {"id": i, "filename": f"support-{i}.pdf", "session_id": "owner",
         "review_state_json": '{"reviewer_note":"Keep this correction"}'}
        for i in (4, 5)
    ]
    monkeypatch.setattr(flow_routes, "_session_id", lambda _session: "owner")
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _owner: files)
    monkeypatch.setattr(app_main, "cached_scan_triage_types", lambda _ids: {})
    monkeypatch.setattr(app_main, "cached_scan_preview_bundles", lambda *_args: {})
    monkeypatch.setattr(flow_routes, "_ocr_file_states", lambda *_args: tuple(
        (row["id"], row["filename"], "completed", False) for row in files
    ))

    def persist(owner, rows, state):
        assert owner == "owner"
        for row in rows:
            if row["id"] in state:
                row["review_state_json"] = json.dumps(state[row["id"]])
        return set(state)

    monkeypatch.setattr(app_main, "_persist_review_state", persist)
    # Separate clients intentionally omit each prior response's cookie overlay.
    for file_id, dtype in ((4, "service_invoice"), (5, "freight_invoice")):
        with TestClient(app_main.app) as client:
            response = client.post(f"/batch/flow/file/{file_id}/type", data={f"document_type_{file_id}": dtype})
        assert response.status_code == 200

    view = flow_routes._scan_view({"session_id": "owner"})
    assert {row.file_id: row.type_value for row in view.documents} == {
        4: "service_invoice", 5: "freight_invoice",
    }
    assert scan_completed_files_have_types(view)
    for row in files:
        state = json.loads(row["review_state_json"])
        assert state["reviewer_note"] == "Keep this correction"
        assert "field_document_review_confirmed" not in state
    # Explicitly clearing a type must also survive a stale cookie.
    with TestClient(app_main.app) as client:
        client.post("/batch/flow/file/4/type", data={"document_type_4": "unknown"})
    view = flow_routes._scan_view({"flow_scan_file_types": {"4": "service_invoice"}})
    assert not scan_completed_files_have_types(view)
    assert next(row for row in view.documents if row.file_id == 4).type_value == "unknown"


def test_scan_seed_replaces_stale_cookie_and_prunes_old_packet_types() -> None:
    """Durable choices win and completed older packets do not grow the cookie."""
    session = {"flow_scan_file_types": {"4": "unknown", "999": "other"}}
    assert _seed_scan_file_types(
        session, ((4, "support.pdf", "completed", False),),
        review_state_types={4: "service_invoice"},
    ) == {4: "service_invoice"}
    assert session["flow_scan_file_types"] == {"4": "service_invoice"}


def test_scan_confirm_uses_fresh_rows_after_saving_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """Finalization must receive the draft bindings written by type confirmation."""
    import app.main as app_main
    from starlette.testclient import TestClient
    from app.pages.batch_flow import routes as flow_routes

    binding = {"value": ""}
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _owner: [
        {"id": 4, "ocr_review_draft_ref_json": binding["value"]},
    ])
    monkeypatch.setattr(flow_routes, "_scan_view", lambda *_args, **_kwargs: ScanView(
        phase="ready_types", documents=(), done_count=1, total_count=1,
    ))
    monkeypatch.setattr(flow_routes, "_persist_scan_file_types", lambda *_args: binding.update(value="new-binding"))
    received = []

    def start(_appmain, _session, files):
        received.append(files[0]["ocr_review_draft_ref_json"])
        return None

    monkeypatch.setattr(flow_routes, "_auto_confirm_and_start", start)
    with TestClient(app_main.app) as client:
        response = client.post("/batch/flow/scan/confirm", data={"document_type_4": "service_invoice"})
    assert response.status_code == 200
    assert received == ["new-binding"]


def test_scan_file_type_post_persists_in_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing a type before the job exists stores the pick for confirm."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    captured: dict[str, object] = {}

    def fake_scan_view(session, error_message: str = "") -> ScanView:
        captured["types"] = dict(session.get("flow_scan_file_types") or {})
        overlay = str((session.get("flow_scan_file_types") or {}).get("4") or "")
        return ScanView(
            phase="ready_types",
            documents=(
                ScanDocumentRow(
                    filename="misc.pdf",
                    file_id=4,
                    status="done",
                    type_value=overlay or "unknown",
                    type_label=overlay or "unknown",
                ),
            ),
            done_count=1,
            total_count=1,
        )

    monkeypatch.setattr(flow_routes, "_scan_view", fake_scan_view)
    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/file/4/type",
            data={"document_type": "inspection_certificate"},
        )

    assert captured["types"] == {"4": "inspection_certificate"}
    assert response.status_code == 200
    assert "inspection_certificate" in response.text
    assert 'id="flow-diffs-body"' not in response.text
    assert response.headers.get("HX-Push-Url") == "false"
    assert response.headers.get("HX-Retarget") == "#flow-scan-panel"


def test_scan_file_type_post_ignores_neighbor_document_type_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A nine-row type POST must store only the URL file, not first-wins neighbors."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    captured: dict[str, object] = {}
    neighbor_types = {
        1: "commercial_invoice",
        2: "health_certificate",
        3: "insurance_certificate",
        4: "notice_of_arrival",
        5: "packing_list",
        6: "bill_of_lading",
        7: "other",
        8: "certificate_of_analysis",
        9: "certificate_of_origin",
    }

    def fake_scan_view(session, error_message: str = "") -> ScanView:
        captured["types"] = dict(session.get("flow_scan_file_types") or {})
        return ScanView(
            phase="ready_types",
            documents=tuple(
                ScanDocumentRow(
                    filename=f"file-{file_id}.pdf",
                    file_id=file_id,
                    status="done",
                    type_value=str(
                        (session.get("flow_scan_file_types") or {}).get(str(file_id))
                        or dtype
                    ),
                    type_label=dtype,
                )
                for file_id, dtype in neighbor_types.items()
            ),
            done_count=9,
            total_count=9,
        )

    monkeypatch.setattr(flow_routes, "_scan_view", fake_scan_view)
    payload = {
        "document_type": "commercial_invoice",
        **{
            f"document_type_{file_id}": dtype
            for file_id, dtype in neighbor_types.items()
        },
    }
    with TestClient(app_main.app) as client:
        response = client.post("/batch/flow/file/7/type", data=payload)

    assert response.status_code == 200
    assert captured["types"] == {"7": "other"}
    assert response.headers.get("HX-Retarget") == "#flow-scan-panel"


def test_scan_last_type_option_does_not_open_diffs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Picking Unknown on Analysis must stay on the type list until Continue."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes

    def fake_scan_view(session, error_message: str = "") -> ScanView:
        overlay = str((session.get("flow_scan_file_types") or {}).get("4") or "")
        return ScanView(
            phase="ready_types",
            documents=(
                ScanDocumentRow(
                    filename="misc.pdf",
                    file_id=4,
                    status="done",
                    type_value=overlay or "unknown",
                    type_label=overlay or "unknown",
                ),
            ),
            done_count=1,
            total_count=1,
        )

    monkeypatch.setattr(flow_routes, "_scan_view", fake_scan_view)
    set_lang("en")
    with TestClient(app_main.app) as client:
        response = client.post(
            "/batch/flow/file/4/type",
            data={"document_type": "unknown"},
        )

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert response.headers.get("HX-Push-Url") == "false"
    assert response.headers.get("HX-Retarget") == "#flow-scan-panel"
    assert 'id="flow-scan-panel"' in response.text
    assert 'id="flow-diffs-body"' not in response.text
    assert 'hx-post="/batch/flow/job-9/scan/continue"' not in response.text


def test_document_type_from_review_value_matches_new_scan_types() -> None:
    """Scan dropdown values must map onto DocumentType without extra aliases."""

    import app.main as app_main
    from customs_assistant.batch.document_intelligence.models import DocumentType

    assert (
        app_main._document_type_from_review_value("health_certificate")
        is DocumentType.HEALTH_CERTIFICATE
    )
    assert (
        app_main._document_type_from_review_value("insurance_certificate")
        is DocumentType.INSURANCE_CERTIFICATE
    )
    assert (
        app_main._document_type_from_review_value("notice_of_arrival")
        is DocumentType.NOTICE_OF_ARRIVAL
    )
    assert (
        app_main._document_type_from_review_value("certificate_of_quality")
        is DocumentType.CERTIFICATE_OF_QUALITY
    )


def test_first_pass_extract_uses_reviewer_file_type() -> None:
    """Confirmed Scan types select the extraction schema on the first pass."""

    import app.main as app_main
    from customs_assistant.batch.document_intelligence.models import DocumentType

    assert (
        app_main._flow_file_type_override(
            9,
            primary_file_id=1,
            file_type_overrides={9: "inspection_certificate"},
        )
        is DocumentType.INSPECTION_CERTIFICATE
    )
    assert (
        app_main._flow_file_type_override(
            1,
            primary_file_id=1,
            file_type_overrides={},
        )
        is DocumentType.COMMERCIAL_INVOICE
    )
    assert (
        app_main._flow_file_type_override(
            9,
            primary_file_id=1,
            file_type_overrides={},
        )
        is None
    )


def _post_flow_proceed(
    monkeypatch: pytest.MonkeyPatch,
    *,
    job_id: str,
    status: JobStatus,
    items: list[ProcessedLineItem] | None = None,
    origin_country: str = "",
    review_approved: bool = True,
) -> tuple[object, list[object], list[tuple[str, str]]]:
    """POST diffs proceed and record whether classification resume was scheduled."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from app.pages.batch_flow import routes as flow_routes
    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    resume_calls: list[object] = []
    duty_calls: list[tuple[str, str]] = []
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(flow_routes, "flow_visible_diffs_resolved", lambda _job: True)
    monkeypatch.setattr(flow_routes, "_flow_ready_for_draft", lambda _job: True)
    monkeypatch.setattr(
        processor,
        "schedule_approved_job_resume",
        lambda *_args, **_kwargs: resume_calls.append(True),
    )

    async def fake_refresh(item, *, duty_service=None, **_kwargs):
        duty_calls.append((str(item.taric_code), str(item.origin_country)))
        if str(item.origin_country or "").strip():
            item.duty_rate = 6.5
            item.duty_amount = 1671.31

    monkeypatch.setattr(flow_routes, "refresh_line_duty_from_taric", fake_refresh)
    with TestClient(app_main.app) as client:
        bound_owner = bind_job_to_client(client, BatchJob(job_id=job_id)).owner_id
        fixture = build_happy_path_golden_packet()
        bundle = fixture.document_bundle
        ledger, command_log = initialize_packet_review_state(
            packet_id=job_id,
            owner_id=bound_owner,
            bundle=bundle,
        )
        job = BatchJob(
            job_id=job_id,
            owner_id=bound_owner,
            status=status,
            document_bundle=bundle,
            document_validation_report=fixture.validation_report,
            packet_snapshot_ledger=ledger,
            packet_review_command_log=command_log,
            items=list(items or []),
        )
        if review_approved:
            assert approve_packet_after_flow_diffs(
                job, actor_id="owner-1", reason="flow_proceed",
            ) is True
        if origin_country:
            apply_diff_value_pick(
                job,
                field_key="country.origin_country",
                value=origin_country,
                actor_id="owner-1",
            )
        if status == JobStatus.COMPLETE:
            from customs_assistant.batch.approved_snapshot_handoff import ApprovedExtractionSnapshotHandoff
            approve_packet_after_flow_diffs(job, actor_id="owner-1", reason="Reviewed fixture")
            approval = job.packet_snapshot_ledger.active_approval
            assert approval is not None
            job.approved_extraction_handoff = ApprovedExtractionSnapshotHandoff(
                status="ready", snapshot_id=approval.snapshot_id,
                snapshot_sha256=approval.snapshot_sha256, approval_id=approval.approval_id,
            )
            job.decision_output_snapshot_id = approval.snapshot_id
            job.decision_output_snapshot_sha256 = approval.snapshot_sha256
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/proceed",
            data={
                "mode": "resolve",
                "origin_country": origin_country,
                "expected_revision": str(job.packet_review_command_log.revision),
            },
            headers={"HX-Request": "true"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )
        if stored is not None:
            job.items[:] = list(stored.items)
    return response, resume_calls, duty_calls


def test_proceed_applies_packet_origin_only_to_inheriting_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Continue must not overwrite explicit or source-specific product origins."""

    explicit = ProcessedLineItem(
        line_number=1,
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="Line one",
        taric_code="3917211090",
        origin_country="JP",
        customs_value=100.0,
        currency="EUR",
        origin_override_records=[
            BatchReviewerOverrideRecord(
                override_id="origin-jp",
                field_path="origin_country",
                old_value="DE",
                new_value="JP",
                reason="flow_draft_manual_override",
            )
        ],
        status=ItemStatus.SUCCESS,
    )
    inherited = ProcessedLineItem(
        line_number=2,
        line_id="decl-line-002",
        source_line_id="goods-002",
        description="Line two",
        taric_code="3917211090",
        origin_country=None,
        customs_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    source = ProcessedLineItem(
        line_number=3,
        line_id="decl-line-003",
        source_line_id="goods-003",
        description="Line three",
        taric_code="3917211090",
        origin_country="CN",
        customs_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )

    response, resume_calls, duty_calls = _post_flow_proceed(
        monkeypatch,
        job_id="flow-proceed-origin-precedence",
        status=JobStatus.COMPLETE,
        items=[explicit, inherited, source],
        origin_country="DE",
    )

    assert resume_calls == []
    assert duty_calls == []
    assert response.status_code == 200
    assert "JP" in response.text
    assert "CN" in response.text


def test_proceed_skips_resume_when_complete_job_already_has_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A draft computed during analysis must open without restarting classification."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE pipe",
        taric_code="3917211090",
        origin_country=None,
        customs_value=25712.5,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    response, resume_calls, duty_calls = _post_flow_proceed(
        monkeypatch,
        job_id="flow-proceed-complete",
        status=JobStatus.COMPLETE,
        items=[item],
        origin_country="DE",
    )

    assert resume_calls == []
    assert duty_calls == []
    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#flow-root"
    assert response.headers["HX-Push-Url"] == "/batch/flow/flow-proceed-complete/draft"
    assert 'id="flow-draft-body"' in response.text
    assert "is-wide flow-pending" not in response.text
    assert "packet needs review" not in response.text.casefold()
    assert "DE" in response.text
    assert "/draft/calculate" not in response.text  # Existing approval is a status, not another action.


def test_proceed_keeps_unbound_results_provisional_until_explicit_calculation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Navigation leaves recalculation to an explicit reviewer action."""

    item = ProcessedLineItem(
        line_number=1,
        description="HDPE pipe",
        taric_code="3917211090",
        origin_country="TR",
        customs_value=25712.5,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    response, resume_calls, duty_calls = _post_flow_proceed(
        monkeypatch,
        job_id="flow-proceed-awaiting",
        status=JobStatus.AWAITING_REVIEW,
        items=[item],
    )

    assert resume_calls == []
    assert duty_calls == []
    assert "3917211090" not in response.text
    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#flow-root"
    assert 'id="flow-draft-body"' in response.text
    assert "is-wide flow-pending" not in response.text


def test_proceed_opens_provisional_draft_without_starting_calculations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """To-draft exposes saved inputs without creating an approval or worker."""

    response, resume_calls, duty_calls = _post_flow_proceed(
        monkeypatch,
        job_id="flow-proceed-draft",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        review_approved=False,
    )

    assert resume_calls == []
    assert duty_calls == []
    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#flow-root"
    assert response.headers["HX-Reswap"] == "outerHTML"
    assert response.headers["HX-Push-Url"] == "/batch/flow/flow-proceed-draft/draft"
    assert "HX-Redirect" not in response.headers
    assert 'id="flow-root"' in response.text
    assert 'id="flow-draft-body"' in response.text
    assert 'id="flow-source-review"' in response.text
    assert "/draft/calculate" in response.text
    assert "The packet needs review before classification can continue." not in response.text


def test_draft_body_uses_four_strip_tiles_not_kv_grid() -> None:
    """The mockup strip replaces the three always-open kv cards."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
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
                    "currency.transaction_currency",
                    ComparisonFieldStatus.MATCH,
                    agreed_value="EUR",
                )
            ),
            worksheet=None,
            flagged=False,
            lodging_office="BG003240",
        )
    )
    assert "flow-strip" in html
    assert "flow-tile-ship" in html
    assert "flow-tile-parties" in html
    assert "flow-tile-totals" in html
    assert "flow-tile-office" in html
    assert "flow-grid-3" not in html
    assert '"field_key": "currency.transaction_currency"' in html
    assert '"field_key": "lodging_office"' in html
    assert 'hx-post="/batch/flow/job-draft/draft/field"' in html
    assert "flow-header-sheet" in html
    assert "flow-col-chip" in html
    assert "flow-cell-chip" in html
    assert "/batch/flow/job-draft/sheet/taric/1" in html
    assert "/batch/flow/job-draft/sheet/origin/1" in html
    assert "/batch/flow/job-draft/sheet/value/1" in html
    assert 'hx-post="/batch/flow/job-draft/line/1/goods"' in html
    assert '"field": "description"' in html
    assert '"field": "package_count"' in html
    assert '"field": "net_mass"' in html
    assert '"field": "gross_mass"' in html
    assert '"field_key": "country.dispatch_country"' not in html
    assert "Click TARIC, origin, or value" in html
    assert "flow-table-toolbar" in html
    assert "bi-info-circle" in html
    assert "flow-table-hint" not in html
    assert "EUR · EUR" not in html
    assert "EUR EUR" not in html


def test_draft_page_centers_sheet_and_keeps_close_route() -> None:
    """Draft chrome uses a centered sheet hook and the existing close endpoint."""

    set_lang("en")
    page = to_xml(render_flow_draft_page("job-draft", Div("body")))
    assert 'id="flow-scrim"' in page
    assert 'hx-get="/batch/flow/sheet/close"' in page
    assert "translate(-50%, -50%)" in FLOW_CSS
    assert "#flow-root .flow-sheet.is-open" in FLOW_CSS
    assert ".flow-table-toolbar" in FLOW_CSS
    assert "inset 3px 0 0 #D97706" in FLOW_CSS
    assert "#flow-draft-body .flow-duty-chip.is-warn" in FLOW_CSS
    assert "display: contents" in FLOW_CSS
    assert "#flow-root > #flow-diffs-footer" in FLOW_CSS
    assert "#flow-root > #flow-diffs-footer {\n  position: static;" in FLOW_CSS
    assert "#flow-draft-body table.flow-data tbody tr { height: 1px; }" in FLOW_CSS
    assert "min-height: 52px;" in FLOW_CSS
    assert "#flow-draft-body .flow-chip-meta" in FLOW_CSS
    assert "flow-nav-pill" not in page
    assert "Assistant — you file" not in page
    assert "job-draft ·" not in page


def test_taric_sheet_accepts_current_code_and_lists_why_bullets() -> None:
    """Accept posts the suggested 10-digit code; why-text is split into bullets."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        taric_description="Polymers of ethylene",
        classification_reasoning="Granules not pipes. Heading 3901. Reject 3917.",
        origin_country="DE",
        customs_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(render_taric_sheet("job-draft", item))
    assert "flow-sheet-centered" in html
    assert 'hx-get="/batch/flow/sheet/close"' in html
    assert "taric" in html
    assert 'hx-post="/batch/flow/job-draft/line/1/override"' in html
    assert "flow-why" in html
    assert "Accept" in html
    assert "Change the code" in html


def test_origin_and_value_sheets_keep_override_kinds() -> None:
    """Origin and value sheets still post the existing override kinds."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=2,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=25712.5,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    origin_html = to_xml(render_origin_sheet("job-draft", item, dispatch_country="TR"))
    value_html = to_xml(render_value_sheet("job-draft", item))
    assert "origin" in origin_html
    assert 'hx-post="/batch/flow/job-draft/line/2/override"' in origin_html
    assert "TR" in origin_html
    assert "value" in value_html
    assert 'hx-post="/batch/flow/job-draft/line/2/override"' in value_html
    assert 'name="transport_eur"' in value_html
    assert 'name="insurance_eur"' in value_html


def test_value_sheet_shows_usd_to_eur_conversion_and_eur_header() -> None:
    """Non-EUR invoice amounts stay labeled USD; the customs total is EUR."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        line_id="decl-line-001",
        description="Phosphoric acid",
        customs_value=9294.28,
        invoice_value=10773.0,
        currency="USD",
        status=ItemStatus.SUCCESS,
    )
    conversion = SimpleNamespace(
        source_currency="USD",
        target_currency="EUR",
        exchange_rate=Decimal("0.86274"),
        invoice_date=date(2026, 6, 17),
        source="ECB customs exchange rate",
        review_required=False,
    )
    line_ws = SimpleNamespace(
        line_id="decl-line-001",
        currency_conversion=conversion,
        valuation_result=SimpleNamespace(currency="EUR", customs_value=Decimal("9294.28")),
    )
    worksheet = SimpleNamespace(
        shipment=SimpleNamespace(
            freight_to_eu_border=0,
            insurance_cost=0,
            incoterm="CIF",
        ),
        lines=[line_ws],
    )
    html = to_xml(render_value_sheet("job-draft", item, worksheet=worksheet))
    assert "USD 9 294.28" not in html
    assert "EUR 9 294.28" in html
    assert 'value="10773.00"' in html
    assert 'name="invoice_amount"' in html
    assert "USD → EUR @ 0.86274" in html
    assert "ECB customs exchange rate" in html
    assert "2026-06-17" in html
    assert "Invoice (EUR)" in html
    assert "converted to eur" in html.lower()


def test_draft_table_uses_eur_customs_value_and_line_measures() -> None:
    """Draft rows keep distinct invoice packages and label customs value in EUR."""

    set_lang("en")
    first = ProcessedLineItem(
        line_number=1,
        line_id="decl-line-001",
        description="Phosphoric acid 85%",
        customs_value=9294.28,
        invoice_value=10773.0,
        currency="USD",
        package_count="380",
        net_mass="13300 kg",
        gross_mass="",
        source_provenance=[
            EvidenceProvenance(source_document="COMMERCIAL INVOICE.pdf"),
        ],
        status=ItemStatus.SUCCESS,
    )
    second = ProcessedLineItem(
        line_number=2,
        line_id="decl-line-002",
        description="Phosphoric acid 85%",
        customs_value=26819.08,
        invoice_value=31086.0,
        currency="USD",
        package_count="24",
        net_mass="39600 kg",
        gross_mass="",
        source_provenance=[
            EvidenceProvenance(source_document="COMMERCIAL INVOICE.pdf"),
        ],
        status=ItemStatus.SUCCESS,
    )
    conversion = SimpleNamespace(
        source_currency="USD",
        target_currency="EUR",
        exchange_rate=Decimal("0.86274"),
        invoice_date=date(2026, 6, 17),
        source="ECB",
        review_required=False,
    )
    worksheet = SimpleNamespace(
        shipment=SimpleNamespace(incoterm="CIF"),
        lines=[
            SimpleNamespace(
                line_id="decl-line-001",
                currency_conversion=conversion,
                valuation_result=SimpleNamespace(currency="EUR"),
            ),
            SimpleNamespace(
                line_id="decl-line-002",
                currency_conversion=conversion,
                valuation_result=SimpleNamespace(currency="EUR"),
            ),
        ],
    )
    html = to_xml(
        render_flow_draft_body(
            "job-draft",
            items=[first, second],
            matrix=_matrix(
                _field(
                    "package.package_count",
                    ComparisonFieldStatus.MATCH,
                    agreed_value="404",
                ),
            ),
            worksheet=worksheet,
            flagged=False,
            lodging_office="BG003240",
        )
    )
    table = html.split("<table", 1)[-1].split("</table>", 1)[0]
    assert "USD 9 294.28" not in table
    assert "EUR 9 294.28" in table
    assert "EUR 26 819.08" in table
    assert 'value="380"' in table
    assert 'value="24"' in table
    assert table.count('value="404"') == 0
    assert 'value="13300 kg"' in table
    assert 'value="39600 kg"' in table


def test_xml_export_modal_always_includes_xml_and_excel_hrefs() -> None:
    """The lodging office value no longer gates Draft XML or Excel."""

    set_lang("en")
    html = to_xml(
        render_export_modal(
            "job-xml",
            can_download=False,
            missing_labels=("Lodging customs office",),
            has_warnings=False,
            lodging_office_missing=True,
            lodging_office_code="BG003240",
            filename_hint="BG415A_job-xml_draft.xml",
        )
    )
    assert "Download draft XML" in html
    assert "/batch/flow/job-xml/export/xml" in html
    assert "/batch/export/job-xml/excel" in html
    assert "Fill in and download XML" not in html


def test_xml_export_modal_lists_non_lodging_blockers_without_hiding_downloads() -> None:
    """Leftover blockers stay visible as warnings; downloads stay enabled."""

    set_lang("en")
    html = to_xml(
        render_export_modal(
            "job-xml",
            can_download=False,
            missing_labels=("BG415A requires a declarant party with a TIN, EORI, or name.",),
            has_warnings=False,
            lodging_office_missing=False,
            filename_hint="BG415A_job-xml_draft.xml",
        )
    )
    assert "only the lodging" not in html.lower()
    assert "declarant party" in html.lower()
    assert "Download draft XML" in html
    assert "/batch/export/job-xml/excel" in html
    assert "Fill in and download XML" not in html


def test_xml_export_modal_uses_draft_xml_readiness_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production readiness exposes can_generate_draft_xml, not can_download."""

    set_lang("en")
    readiness = SimpleNamespace(
        can_generate_draft_xml=True,
        can_generate_xml=True,
        blocking_issues=(),
        issues=(),
    )
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._declaration_context",
        lambda _job: (SimpleNamespace(readiness=readiness), {}, {}),
    )
    html = to_xml(
        _export_modal(SimpleNamespace(job_id="job-xml-ready", bg415a_export_state=None))
    )
    assert "Download draft XML" in html
    assert "/batch/flow/job-xml-ready/export/xml" in html
    assert "/batch/export/job-xml-ready/excel" in html
    assert "Fill in and download XML" not in html


def test_xml_export_modal_downloads_when_readiness_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocked BG415A readiness must not hide Draft XML or Excel."""

    set_lang("en")
    readiness = SimpleNamespace(
        can_generate_draft_xml=False,
        can_generate_xml=False,
        blocking_issues=(
            SimpleNamespace(
                issue_id="lodging_office",
                message="Lodging customs office",
                severity="blocking",
            ),
        ),
        issues=(),
    )
    monkeypatch.setattr(
        "app.pages.batch_flow.routes._declaration_context",
        lambda _job: (SimpleNamespace(readiness=readiness), {}, {}),
    )
    html = to_xml(
        _export_modal(SimpleNamespace(job_id="job-xml-blocked", bg415a_export_state=None))
    )
    assert "Download draft XML" in html
    assert "/batch/flow/job-xml-blocked/export/xml" in html
    assert "/batch/export/job-xml-blocked/excel" in html
    assert "Lodging customs office" in html
    assert "Fill in and download XML" not in html



def test_draft_recalculating_state_uses_skeletons_and_locks_export() -> None:
    """TARIC/value/duty are visibly pending while the draft is recalculated."""

    set_lang("bg")
    item = ProcessedLineItem(
        line_number=1,
        description="HDPE pipe",
        taric_code="3901209000",
        origin_country="DE",
        package_count="935",
        net_mass="23375 kg",
        status=ItemStatus.SUCCESS,
    )
    html = to_xml(
        render_flow_draft_body(
            "job-refreshing",
            items=[item],
            matrix=_matrix(),
            worksheet=None,
            flagged=False,
            lodging_office="",
            refresh_state="refreshing",
        )
    )

    assert "Преизчисляване на черновата..." in html
    assert "Прилагане на избраните различия" in html
    assert html.count("flow-skeleton-cell") == 3
    assert "⟳ Изчисляване..." in html
    assert "disabled" in html
