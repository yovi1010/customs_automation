"""AUDIT-BATCH-008 regressions for reviewed primary-invoice resolution."""

from __future__ import annotations

from types import SimpleNamespace

from fasthtml.core import to_xml

import app.main as app_main
from app.main import (
    _persist_review_state,
    _resolved_primary_batch_file,
    _review_state_from_form,
    _shipment_has_confirmed_primary_invoice,
)
from app.pages.batch.fasthtml_routes import OcrTextPanel
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentInput,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationStatus,
)

INVOICE_TEXT = """
COMMERCIAL INVOICE
Invoice No: INV-2026-008
Invoice Date: 2026-07-01
Seller: Synthetic Exporter Ltd
Buyer: Synthetic Importer AD
Incoterms: CIF Varna
Currency: EUR
Description | Quantity | Unit Price | Amount
Industrial filter aid | 1000 KG | 1.00 EUR | 1000.00 EUR
Total Amount: 1000.00 EUR
"""


class _FakeBatchFiles:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    def update(self, values: dict[str, object], row_id: int) -> None:
        row = next(item for item in self.rows if item["id"] == row_id)
        row.update(values)


def _invoice_input(
    filename: str,
    *,
    file_id: int,
    selected: bool = False,
) -> DocumentInput:
    return DocumentInput(
        filename=filename,
        text=INVOICE_TEXT,
        file_id=file_id,
        is_primary=selected,
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=selected,
    )


def test_filename_hint_and_queue_order_cannot_create_a_primary_invoice() -> None:
    """A commercial-invoice filename is only a weak hint without invoice facts."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial invoice.pdf",
                text="COMMERCIAL INVOICE",
                tentative_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ]
    )

    assert bundle.primary_goods_document is None
    assert bundle.documents[0].primary_invoice_selection_decision == "rejected_weak_evidence"


def test_reviewed_primary_resolves_to_its_source_upload_not_first_file() -> None:
    """A selected invoice segment maps back to its source upload deterministically."""

    files = [
        {"id": 1, "filename": "packing_list.pdf", "is_primary": False},
        {"id": 2, "filename": "invoice_packet.pdf", "is_primary": False},
    ]
    bundle = DocumentBundle(
        bundle_id="set8",
        documents=[
            DocumentRecord(
                document_id="invoice-segment",
                filename="invoice_packet.pdf#pages=3",
                parent_filename="invoice_packet.pdf",
                source_file_id=2,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document="invoice_packet.pdf#pages=3",
        primary_goods_document_id="invoice-segment",
    )

    resolved = _resolved_primary_batch_file(files, bundle)

    assert resolved is files[1]


def test_pinned_upload_name_resolves_page_segment_primary_invoice() -> None:
    """Pinned upload names still bind the page-segment commercial invoice."""

    files = [
        {"id": 141, "filename": "CMR.pdf", "is_primary": False},
        {"id": 142, "filename": "commercial_invoice.pdf", "is_primary": True},
    ]
    bundle = DocumentBundle(
        bundle_id="hostalen",
        documents=[
            DocumentRecord(
                document_id="file-142-pages-1",
                filename="commercial_invoice.pdf#pages=1",
                parent_filename="commercial_invoice.pdf",
                source_file_id=142,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document="commercial_invoice.pdf",
        primary_goods_document_id="file-142-pages-1",
    )

    assert _shipment_has_confirmed_primary_invoice(bundle) is True
    assert _resolved_primary_batch_file(files, bundle) is files[1]


def test_review_correction_survives_reload_and_invalidates_cached_bundle(
    monkeypatch,
) -> None:
    """Server-side review state is durable and removes stale derived evidence."""

    rows = [
        {
            "id": 8,
            "filename": "invoice.pdf",
            "session_id": "audit-session",
            "is_primary": False,
            "review_state_json": "",
        }
    ]
    table = _FakeBatchFiles(rows)
    monkeypatch.setattr(app_main, "batch_files", table)
    app_main._document_bundle_cache[8] = SimpleNamespace(stale=True)
    correction = {
        8: {
            "field_document_type": "commercial_invoice",
            "field_document_role": "primary_goods_invoice",
            "field_document_review_confirmed": "true",
        }
    }

    changed = _persist_review_state("audit-session", rows, correction)
    reloaded = _review_state_from_form({}, rows)
    html = to_xml(
        OcrTextPanel(
            INVOICE_TEXT,
            filename="invoice.pdf",
            file_id=8,
            review_state=reloaded,
        )
    )

    assert changed == {8}
    assert 8 not in app_main._document_bundle_cache
    assert reloaded == correction
    assert "primary_goods_invoice" in html
    assert "field_document_review_confirmed" in html


def test_matching_invoice_representations_are_linked_to_one_transaction() -> None:
    """A reviewed primary PDF and matching e-invoice retain an auditable link."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _invoice_input("commercial_invoice.pdf", file_id=1, selected=True),
            _invoice_input("electronic_invoice.xml", file_id=2),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    assert any(
        link.source_entity_id == "upload:2"
        and link.target_entity_id == "upload:1"
        and link.link_type == "represents_same_invoice_transaction"
        for link in bundle.entity_graph.links
    )


def test_ambiguous_strong_invoices_remain_blocked_for_invoice_domains() -> None:
    """Two plausible invoices require review instead of archive-order selection."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _invoice_input("invoice_a.pdf", file_id=1),
            _invoice_input("invoice_b.pdf", file_id=2),
        ]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.status is DocumentValidationStatus.BLOCKED
    assert report.requires_primary_invoice_confirmation is True
