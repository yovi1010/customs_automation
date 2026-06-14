"""CA-P1-020 reconciler modularization, parallelism, and telemetry tests."""

from __future__ import annotations

import logging
import random
import time

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)

INVOICE_TEXT = """
Commercial Invoice
Invoice Number: CI-1
Product Widgets
Goods value 100.00 EUR
Country of origin: China
"""

PACKING_TEXT = """
Packing List
Product Widgets
Package count: 20 cartons
Gross weight: 100 KG
"""

ORIGIN_TEXT = """
Movement Certificate EUR.1
Country of origin: Norway
"""


def test_document_reconciler_public_import_remains_compatible() -> None:
    """Package refactor should keep the public class import stable."""

    from customs_assistant.batch.document_intelligence.reconciler import (
        DocumentReconciler as ImportedReconciler,
    )

    assert ImportedReconciler is DocumentReconciler


def test_reconcile_documents_parallel_matches_sequential_output() -> None:
    """Parallel processing should preserve deterministic bundle output."""

    documents = [
        DocumentInput(filename="commercial_invoice.pdf", text=INVOICE_TEXT, is_primary=True),
        DocumentInput(filename="packing_list.pdf", text=PACKING_TEXT),
        DocumentInput(filename="eur1.pdf", text=ORIGIN_TEXT),
    ]

    sequential = DocumentReconciler(parallel_enabled=False).reconcile_documents(documents)
    parallel = DocumentReconciler(parallel_enabled=True).reconcile_documents(documents)

    assert parallel.model_dump() == sequential.model_dump()


def test_reconcile_documents_parallel_ordering_remains_stable() -> None:
    """Randomized input ordering should keep source-priority outcomes stable."""

    documents = [
        DocumentInput(filename="commercial_invoice.pdf", text=INVOICE_TEXT, is_primary=True),
        DocumentInput(filename="packing_list.pdf", text=PACKING_TEXT),
        DocumentInput(filename="eur1.pdf", text=ORIGIN_TEXT),
    ]
    rng = random.Random(42)
    selected_values: set[tuple[str, str | None]] = set()

    for _ in range(20):
        shuffled = list(documents)
        rng.shuffle(shuffled)
        bundle = DocumentReconciler(parallel_enabled=True).reconcile_documents(shuffled)
        assert bundle.declaration_facts.invoice.goods_value is not None
        selected_values.add(
            (
                str(bundle.declaration_facts.invoice.goods_value.value),
                bundle.primary_goods_document,
            )
        )

    assert selected_values == {("100.00 EUR", "commercial_invoice.pdf")}


def test_reconcile_documents_parallel_performance_smoke(monkeypatch) -> None:
    """Mocked child extraction should use parallel workers for large bundles."""

    def slow_child_bundle(
        self: DocumentReconciler,
        document: DocumentInput,
    ) -> DocumentBundle:
        """Return a minimal bundle after simulated extractor latency."""

        time.sleep(0.05)
        return DocumentBundle(
            bundle_id=f"bundle-{document.filename}",
            documents=[
                DocumentRecord(
                    filename=document.filename,
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    confidence=0.8,
                )
            ],
        )

    monkeypatch.setattr(
        DocumentReconciler,
        "_reconcile_child_document",
        slow_child_bundle,
    )
    documents = [DocumentInput(filename=f"invoice_{index}.pdf", text="Commercial Invoice") for index in range(20)]

    started = time.perf_counter()
    bundle = DocumentReconciler(parallel_enabled=True).reconcile_documents(documents)
    elapsed = time.perf_counter() - started

    assert len(bundle.documents) == 20
    assert elapsed < 0.8


def test_primary_selection_telemetry_branches(caplog) -> None:
    """All primary-selection branches should emit structured events."""

    reconciler = DocumentReconciler(parallel_enabled=False)
    caplog.set_level(
        logging.INFO,
        logger="customs_assistant.batch.document_intelligence.reconciler.merging",
    )

    ci = DocumentRecord(
        filename="ci.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        confidence=0.82,
    )
    ci_high = ci.model_copy(update={"filename": "ci_high.pdf", "confidence": 0.9})
    ci_marked = ci.model_copy(update={"filename": "ci_marked.pdf", "confidence": 0.81})
    packing = DocumentRecord(
        filename="packing.pdf",
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
        confidence=0.8,
    )
    transport = DocumentRecord(
        filename="transport.pdf",
        document_type=DocumentType.FREIGHT_INVOICE,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        confidence=0.82,
    )

    reconciler._select_primary_document([ci], [DocumentInput(filename="ci.pdf", text="x")])
    reconciler._select_primary_document(
        [ci_high, ci_marked],
        [DocumentInput(filename="ci_marked.pdf", text="x", is_primary=True)],
    )
    reconciler._select_primary_document(
        [ci, ci_high],
        [
            DocumentInput(filename="ci.pdf", text="x"),
            DocumentInput(filename="ci_high.pdf", text="x"),
        ],
    )
    reconciler._select_primary_document(
        [packing],
        [DocumentInput(filename="packing.pdf", text="x")],
    )
    reconciler._select_primary_document(
        [transport],
        [DocumentInput(filename="transport.pdf", text="x", is_primary=True)],
    )

    events = [getattr(record, "event", "") for record in caplog.records]
    assert "primary_selected_single_ci" in events
    assert "primary_selected_explicit_user_choice" in events
    assert "primary_not_found_multiple_ci_requires_review" in events
    assert "primary_not_found_missing_ci" in events
    assert "primary_not_found_non_commercial_marked" in events
