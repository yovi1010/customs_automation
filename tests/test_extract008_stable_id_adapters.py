"""EXTRACT-008 regressions for immutable document joins in downstream adapters."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from customs_assistant.batch.decision_pipeline import (
    _primary_invoice_scope_document_ids,
)
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.declaration_valuation import (
    _charge_association,
    _fact_source_identity_for_bundle,
    transport_route_legs_from_bundle,
)
from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
    PacketEntityGraph,
)
from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentInput,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
    GoodsLineCandidate,
    InvoiceLineExtractionResult,
    PrimaryInvoiceScope,
    PrimaryInvoiceScopeSegment,
    TransportDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.reconciler.conflicts import (
    ReconcilerConflictMixin,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance, ShipmentRouteLeg

if TYPE_CHECKING:
    import pytest


def _fact(
    key: str,
    value: str,
    *,
    source_document: str,
    source_document_id: str = "",
    category: DeclarationFactCategory = DeclarationFactCategory.INVOICE,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=Decimal("0.95"),
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_document_id=source_document_id,
                field_path=key,
                excerpt=f"{key}: {value}",
                confidence=Decimal("0.95"),
            )
        ],
    )


def _approved_link(source_id: str, target_id: str) -> EntityGraphLink:
    return EntityGraphLink(
        link_id=f"link:{source_id}:{target_id}",
        source_entity_id=source_id,
        target_entity_id=target_id,
        link_type="supports_transaction",
        confidence=Decimal("1"),
        decision=LinkDecision.APPROVED,
        reviewer_command_id="review-command-1",
        usable_for=("valuation", "classification"),
        shipment_linkage="primary_current_shipment",
    )


def _duplicate_name_bundle() -> DocumentBundle:
    records = [
        DocumentRecord(
            document_id="invoice-id",
            filename="commercial_invoice.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            document_id="charge-approved-id",
            filename="charges.pdf",
            document_type=DocumentType.SERVICE_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
        ),
        DocumentRecord(
            document_id="charge-other-id",
            filename="charges.pdf",
            document_type=DocumentType.SERVICE_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
        ),
    ]
    return DocumentBundle(
        bundle_id="packet-1",
        documents=records,
        primary_goods_document="commercial_invoice.pdf",
        primary_goods_document_id="invoice-id",
        entity_graph=PacketEntityGraph(
            packet_id="packet-1",
            entities=tuple(
                GraphEntity(
                    entity_id=record.document_id,
                    entity_type=GraphEntityType.DOCUMENT,
                    source_document_id=record.document_id,
                )
                for record in records
            ),
            links=(_approved_link("charge-approved-id", "invoice-id"),),
        ),
    )


def test_id_only_primary_does_not_admit_unlinked_origin_evidence() -> None:
    """A stable primary ID must scope origin even without a display filename."""

    bundle = DocumentBundle(
        bundle_id="id-only-primary",
        documents=[
            DocumentRecord(
                document_id="invoice-id",
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(
                document_id="coo-id",
                filename="certificate.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
            ),
        ],
        primary_goods_document_id="invoice-id",
        origin_evidence=DocumentOriginEvidence(
            claimed_origin=EvidenceFact(
                key="origin.claimed_country",
                value="CN",
                provenance=[
                    EvidenceProvenance(
                        source_document="certificate.pdf",
                        source_document_id="coo-id",
                    )
                ],
            )
        ),
    )

    context = bundle.origin_supporting_context_for_primary()

    assert "country_of_origin" not in context
    assert "claimed_origin_country" not in context


def test_explicit_primary_selection_uses_upload_identity_with_duplicate_names() -> None:
    """A reviewer-selected upload remains distinct from a same-named invoice."""

    selected = DocumentInput(
        filename="invoice.pdf",
        file_id=1,
        is_primary=True,
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        text="""
        COMMERCIAL INVOICE
        Invoice No: SELECTED-001
        Seller: Synthetic Exporter Ltd
        Buyer: Synthetic Importer Ltd
        Description: Selected industrial pump
        Quantity: 2 PCS
        Unit price: 500.00 EUR
        Total amount: 1000.00 EUR
        """,
    )
    same_named_other = DocumentInput(
        filename="invoice.pdf",
        file_id=2,
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        text="""
        COMMERCIAL INVOICE
        Invoice No: OTHER-002
        Seller: Other Synthetic Exporter Ltd
        Buyer: Other Synthetic Importer Ltd
        Description: Unselected steel valve
        Quantity: 3 PCS
        Unit price: 200.00 EUR
        Total amount: 600.00 EUR
        """,
    )

    bundle = DocumentReconciler().reconcile_documents(
        [selected, same_named_other],
        packet_id="duplicate-name-packet",
    )

    assert bundle.primary_goods_document_id == "upload:1"
    assert [record.document_id for record in bundle.documents if record.role is DocumentRole.PRIMARY_GOODS_INVOICE] == [
        "upload:1"
    ]
    assert bundle.supporting_documents == ["invoice.pdf"]
    assert bundle.primary_invoice_scope is not None
    assert [segment.document_id for segment in bundle.primary_invoice_scope.included_segments] == ["upload:1"]


def test_primary_selection_trace_uses_record_identity_for_duplicate_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the selected same-named record receives the selected audit label."""

    selected = DocumentRecord(
        document_id="invoice-selected",
        filename="invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    rejected = DocumentRecord(
        document_id="invoice-rejected",
        filename="invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    inputs = [
        DocumentInput(filename="invoice.pdf", file_id=1, text="Commercial Invoice"),
        DocumentInput(filename="invoice.pdf", file_id=2, text="Invoice reference copy"),
    ]
    child_bundles = [
        DocumentBundle(documents=[selected]),
        DocumentBundle(documents=[rejected]),
    ]
    reconciler = DocumentReconciler()
    monkeypatch.setattr(
        reconciler,
        "_primary_invoice_evidence_score",
        lambda record, _document_input, _bundle: (7.0, ["strong"]) if record is selected else (2.0, ["weak"]),
    )

    result = reconciler._select_primary_document(
        [selected, rejected],
        inputs,
        child_bundles,
    )

    assert result is selected
    assert selected.primary_invoice_selection_decision == "selected_strongest_evidence"
    assert rejected.primary_invoice_selection_decision == "rejected_weak_evidence"


def test_identical_content_uploads_without_external_ids_get_distinct_instances() -> None:
    """Content fallback identity distinguishes uploads without using filenames."""

    invoice_text = """
    Commercial Invoice
    Invoice number INV-SAME-CONTENT
    Product: Steel screws
    Quantity: 100 PCS
    Goods value: 500 EUR
    """

    def reconcile(first_name: str, second_name: str) -> DocumentBundle:
        return DocumentReconciler(parallel_enabled=False).reconcile_documents(
            [
                DocumentInput(
                    filename=first_name,
                    text=invoice_text,
                    is_primary=True,
                    layout_artifacts=[OcrLayoutArtifact(artifact_id="same-content-artifact-1")],
                ),
                DocumentInput(
                    filename=second_name,
                    text=invoice_text,
                    layout_artifacts=[OcrLayoutArtifact(artifact_id="same-content-artifact-2")],
                ),
            ],
            packet_id="same-content-uploads",
        )

    original = reconcile("invoice-a.pdf", "invoice-b.pdf")
    renamed = reconcile("renamed-a.pdf", "renamed-b.pdf")
    original_ids = [record.document_id for record in original.documents]
    renamed_ids = [record.document_id for record in renamed.documents]

    assert len(original_ids) == 2
    assert len(set(original_ids)) == 2
    assert original_ids == renamed_ids
    assert all(document_id.startswith("content:") for document_id in original_ids)
    assert all("invoice" not in document_id for document_id in original_ids)
    assert [record.source_artifact_ids for record in original.documents] == [
        ["same-content-artifact-1"],
        ["same-content-artifact-2"],
    ]


def test_layout_lineage_uses_stable_identity_and_legacy_names_must_be_unique() -> None:
    """Duplicate display names cannot move OCR artifact authority across uploads."""

    records = [
        DocumentRecord(document_id="upload:1", filename="invoice.pdf"),
        DocumentRecord(document_id="upload:2", filename="invoice.pdf"),
        DocumentRecord(filename="unique-legacy.pdf"),
        DocumentRecord(filename="ambiguous-legacy.pdf"),
    ]
    documents = [
        DocumentInput(
            filename="invoice.pdf",
            file_id=1,
            text="first upload",
            layout_artifacts=[OcrLayoutArtifact(artifact_id="artifact-1")],
        ),
        DocumentInput(
            filename="invoice.pdf",
            file_id=2,
            text="second upload",
            layout_artifacts=[OcrLayoutArtifact(artifact_id="artifact-2")],
        ),
        DocumentInput(
            filename="unique-legacy.pdf",
            text="unique legacy upload",
            layout_artifacts=[OcrLayoutArtifact(artifact_id="artifact-legacy")],
        ),
        DocumentInput(
            filename="ambiguous-legacy.pdf",
            text="ambiguous legacy upload one",
            layout_artifacts=[OcrLayoutArtifact(artifact_id="artifact-ambiguous-1")],
        ),
        DocumentInput(
            filename="ambiguous-legacy.pdf",
            text="ambiguous legacy upload two",
            layout_artifacts=[OcrLayoutArtifact(artifact_id="artifact-ambiguous-2")],
        ),
    ]

    DocumentReconciler._attach_layout_lineage(records, documents)

    assert records[0].source_artifact_ids == ["artifact-1"]
    assert records[1].source_artifact_ids == ["artifact-2"]
    assert records[2].source_artifact_ids == ["artifact-legacy"]
    assert records[3].source_artifact_ids == []


def test_invoice_extraction_scope_rejects_same_name_non_primary_stable_id() -> None:
    """A same-named upload cannot contribute rows to another invoice's scope."""

    primary_candidate = GoodsLineCandidate(
        candidate_id="primary-line",
        description="Selected primary product",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="invoice-primary-id",
                row_number=1,
            )
        ],
    )
    same_named_other = GoodsLineCandidate(
        candidate_id="other-line",
        description="Unselected same-name product",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="invoice-other-id",
                row_number=1,
            )
        ],
    )
    filename_only_modern = GoodsLineCandidate(
        candidate_id="filename-only-modern",
        description="Untrusted filename-only product",
        provenance=[EvidenceProvenance(source_document="invoice.pdf", row_number=2)],
    )
    child_bundles = [
        DocumentBundle(
            documents=[
                DocumentRecord(
                    document_id="invoice-primary-id",
                    filename="invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                )
            ],
            goods_candidates=[primary_candidate, filename_only_modern],
        ),
        DocumentBundle(
            documents=[
                DocumentRecord(
                    document_id="invoice-other-id",
                    filename="invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                )
            ],
            goods_candidates=[same_named_other],
        ),
    ]
    scope = PrimaryInvoiceScope(
        selected_primary_document="invoice.pdf",
        included_segments=[
            PrimaryInvoiceScopeSegment(
                document_id="invoice-primary-id",
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                included_for="primary_invoice",
            )
        ],
    )

    result = DocumentReconciler()._merge_invoice_line_extraction_results(
        child_bundles,
        candidates=[primary_candidate, same_named_other, filename_only_modern],
        primary_invoice_scope=scope,
    )

    assert [candidate.description for candidate in result.candidates] == ["Selected primary product"]
    assert {
        provenance.source_document_id for candidate in result.candidates for provenance in candidate.provenance
    } == {"invoice-primary-id"}


def test_invoice_extraction_scope_binds_only_unique_legacy_provenance_id() -> None:
    """One stable row ID may bind to one unique legacy record, never ambiguously."""

    def merge(
        records: list[DocumentRecord],
        source_ids: tuple[str, ...],
    ) -> InvoiceLineExtractionResult:
        candidate = GoodsLineCandidate(
            candidate_id="legacy-stable-line",
            description="Legacy scoped product",
            provenance=[
                EvidenceProvenance(
                    source_document="legacy-invoice.pdf",
                    source_document_id=source_id,
                    row_number=index,
                )
                for index, source_id in enumerate(source_ids, 1)
            ],
        )
        bundle = DocumentBundle(
            documents=records,
            goods_candidates=[candidate],
        )
        scope = PrimaryInvoiceScope(
            selected_primary_document="legacy-invoice.pdf",
            included_segments=[
                PrimaryInvoiceScopeSegment(
                    filename="legacy-invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    included_for="primary_invoice",
                )
            ],
        )
        return DocumentReconciler()._merge_invoice_line_extraction_results(
            [bundle],
            candidates=[candidate],
            primary_invoice_scope=scope,
        )

    unique = merge(
        [
            DocumentRecord(
                filename="legacy-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            )
        ],
        ("layout-artifact-id",),
    )
    multiple_ids = merge(
        [
            DocumentRecord(
                filename="legacy-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            )
        ],
        ("layout-artifact-a", "layout-artifact-b"),
    )
    duplicate_filename = merge(
        [
            DocumentRecord(
                filename="legacy-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            ),
            DocumentRecord(
                filename="legacy-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            ),
        ],
        ("layout-artifact-id",),
    )

    assert [candidate.description for candidate in unique.candidates] == ["Legacy scoped product"]
    assert multiple_ids.candidates == []
    assert duplicate_filename.candidates == []


def test_decision_scope_uses_segment_ids_and_only_unique_legacy_names() -> None:
    """Primary scope IDs never expand through a duplicate display filename."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(document_id="invoice-a", filename="invoice.pdf"),
            DocumentRecord(document_id="invoice-b", filename="invoice.pdf"),
            DocumentRecord(document_id="continuation-id", filename="continuation.pdf"),
            DocumentRecord(document_id="ambiguous-a", filename="ambiguous.pdf"),
            DocumentRecord(document_id="ambiguous-b", filename="ambiguous.pdf"),
        ],
        primary_goods_document="invoice.pdf",
        primary_goods_document_id="invoice-a",
        primary_invoice_scope=PrimaryInvoiceScope(
            selected_primary_document="invoice.pdf",
            included_segments=[
                PrimaryInvoiceScopeSegment(
                    document_id="invoice-a",
                    filename="invoice.pdf",
                    included_for="primary_invoice",
                ),
                PrimaryInvoiceScopeSegment(
                    filename="continuation.pdf",
                    included_for="invoice_continuation",
                ),
                PrimaryInvoiceScopeSegment(
                    filename="ambiguous.pdf",
                    included_for="invoice_continuation",
                ),
            ],
        ),
    )

    assert _primary_invoice_scope_document_ids(bundle) == [
        "invoice-a",
        "continuation-id",
    ]
    assert _primary_invoice_scope_document_ids(
        DocumentBundle(
            documents=[
                DocumentRecord(
                    document_id="standalone-primary-id",
                    filename="standalone.pdf",
                )
            ],
            primary_goods_document="standalone.pdf",
            primary_goods_document_id="standalone-primary-id",
        )
    ) == ["standalone-primary-id"]


def test_empty_graph_preserves_stable_ids_for_duplicate_invoice_names() -> None:
    """Graph absence cannot collapse stable same-name invoice provenance."""

    primary_line = DeclarationGoodsLine(
        line_id="line-primary",
        description=_fact(
            "goods.description",
            "Primary centrifugal pump assembly",
            source_document="invoice.pdf",
            source_document_id="invoice-a",
            category=DeclarationFactCategory.GOODS,
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    other_line = DeclarationGoodsLine(
        line_id="line-other",
        description=_fact(
            "goods.description",
            "Other industrial valve assembly",
            source_document="invoice.pdf",
            source_document_id="invoice-b",
            category=DeclarationFactCategory.GOODS,
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    records = [
        DocumentRecord(
            document_id="invoice-a",
            filename="invoice.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        DocumentRecord(
            document_id="invoice-b",
            filename="invoice.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
        ),
    ]

    result = normalize_declaration_lines(
        DeclarationFactBundle(goods=GoodsDeclarationFacts(lines=[primary_line, other_line])),
        source_document_types={"invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="invoice.pdf",
        primary_invoice_scope_documents=["invoice.pdf"],
        primary_goods_document_id="invoice-a",
        primary_invoice_scope_document_ids=["invoice-a"],
        entity_graph=PacketEntityGraph(),
        document_records=records,
    )

    assert [line.source_line_id for line in result.lines] == ["line-primary"]
    assert result.lines[0].document_references[0].source_document_id == "invoice-a"


def test_empty_graph_duplicate_legacy_names_fail_closed_but_unique_name_works() -> None:
    """Filename-only normalization is allowed solely for one matching record."""

    def legacy_line(line_id: str, filename: str, description: str) -> DeclarationGoodsLine:
        return DeclarationGoodsLine(
            line_id=line_id,
            description=_fact(
                "goods.description",
                description,
                source_document=filename,
                category=DeclarationFactCategory.GOODS,
            ),
            source_document_type=DocumentType.COMMERCIAL_INVOICE,
        )

    ambiguous = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    legacy_line("legacy-a", "invoice.pdf", "First legacy pump assembly"),
                    legacy_line("legacy-b", "invoice.pdf", "Second legacy valve assembly"),
                ]
            )
        ),
        primary_goods_document="invoice.pdf",
        entity_graph=PacketEntityGraph(),
        document_records=[
            DocumentRecord(
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            ),
            DocumentRecord(
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            ),
        ],
    )
    unique = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    legacy_line(
                        "legacy-unique",
                        "unique-invoice.pdf",
                        "Unique legacy pump assembly",
                    )
                ]
            )
        ),
        primary_goods_document="unique-invoice.pdf",
        entity_graph=PacketEntityGraph(),
        document_records=[
            DocumentRecord(
                filename="unique-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            )
        ],
    )

    assert ambiguous.lines == []
    assert any(warning.severity == "blocked" for warning in ambiguous.missing_source_warnings)
    assert [line.source_line_id for line in unique.lines] == ["legacy-unique"]


def test_invoice_extraction_scope_rejects_filename_only_modern_candidate() -> None:
    """A modern stable record cannot authorize candidate provenance by filename."""

    stable = GoodsLineCandidate(
        candidate_id="stable-line",
        description="Stable primary product",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="invoice-primary-id",
                row_number=1,
            )
        ],
    )
    filename_only = GoodsLineCandidate(
        candidate_id="filename-only-line",
        description="Filename-only product",
        provenance=[EvidenceProvenance(source_document="invoice.pdf", row_number=2)],
    )
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                document_id="invoice-primary-id",
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            )
        ],
        goods_candidates=[stable, filename_only],
    )
    scope = PrimaryInvoiceScope(
        selected_primary_document="invoice.pdf",
        included_segments=[
            PrimaryInvoiceScopeSegment(
                document_id="invoice-primary-id",
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                included_for="primary_invoice",
            )
        ],
    )

    result = DocumentReconciler()._merge_invoice_line_extraction_results(
        [bundle],
        candidates=[stable, filename_only],
        primary_invoice_scope=scope,
    )

    assert [candidate.description for candidate in result.candidates] == ["Stable primary product"]


def test_legacy_primary_helper_fails_closed_on_duplicate_display_names() -> None:
    """A legacy filename hint cannot choose between same-named invoice records."""

    records = [
        DocumentRecord(
            document_id=f"upload:{file_id}",
            filename="invoice.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        )
        for file_id in (1, 2)
    ]
    ambiguous = DocumentReconciler()._select_primary_document(
        records,
        [DocumentInput(filename="invoice.pdf", text="invoice", is_primary=True)],
    )
    stable = DocumentReconciler()._select_primary_document(
        records,
        [
            DocumentInput(
                filename="invoice.pdf",
                text="invoice",
                file_id=2,
                is_primary=True,
            )
        ],
    )

    assert ambiguous is None
    assert stable is records[1]


def test_fact_merge_resolves_stable_id_before_display_filename() -> None:
    """A renamed source retains authority through its immutable document ID."""

    fact = _fact(
        "invoice.invoice_number",
        "INV-42",
        source_document="old-upload-name.pdf",
        source_document_id="invoice-id",
    )

    result = merge_declaration_fact_candidates(
        fact.key,
        [fact],
        {
            "old-upload-name.pdf": DocumentType.PACKING_LIST,
            "invoice-id": DocumentType.COMMERCIAL_INVOICE,
        },
        {
            "old-upload-name.pdf": DocumentRole.SUPPORTING_PACKING,
            "invoice-id": DocumentRole.PRIMARY_GOODS_INVOICE,
        },
        primary_source_documents={"invoice-id"},
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "INV-42"
    assert "primary_commercial_invoice_authority" in result.selected_fact.notes


def test_fact_merge_does_not_fallback_to_filename_for_unknown_stable_id() -> None:
    """A stable source cannot borrow authority from a same-named record."""

    fact = _fact(
        "invoice.invoice_number",
        "BORROWED-42",
        source_document="commercial_invoice.pdf",
        source_document_id="different-upload-id",
    )

    result = merge_declaration_fact_candidates(
        fact.key,
        [fact],
        {"commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        {"commercial_invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE},
        primary_source_documents={"commercial_invoice.pdf"},
    )

    assert result.selected_fact is None
    assert len(result.rejected_alternatives) == 1
    assert result.rejected_alternatives[0].requires_confirmation is True


def test_charge_association_uses_stable_id_with_duplicate_filenames() -> None:
    """A same-named charge cannot borrow another upload's approved graph link."""

    bundle = _duplicate_name_bundle()

    association = _charge_association(
        bundle,
        "charges.pdf",
        evidence_refs=(
            EvidenceProvenance(
                source_document="charges.pdf",
                source_document_id="charge-other-id",
            ),
        ),
    )
    conflicting_ids = _charge_association(
        bundle,
        "charges.pdf",
        evidence_refs=(
            EvidenceProvenance(
                source_document="charges.pdf",
                source_document_id="charge-approved-id",
            ),
            EvidenceProvenance(
                source_document="charges.pdf",
                source_document_id="charge-other-id",
            ),
        ),
    )
    known_and_unknown_ids = _charge_association(
        bundle,
        "charges.pdf",
        evidence_refs=(
            EvidenceProvenance(
                source_document="charges.pdf",
                source_document_id="charge-approved-id",
            ),
            EvidenceProvenance(
                source_document="charges.pdf",
                source_document_id="missing-charge-id",
            ),
        ),
    )

    assert association.status == "review_required"
    assert "stable document link" in association.reason
    assert conflicting_ids.status == "review_required"
    assert "multiple source documents" in conflicting_ids.reason
    assert known_and_unknown_ids.status == "review_required"
    assert "does not resolve" in known_and_unknown_ids.reason


def test_charge_association_survives_rename_and_legacy_ambiguity_fails_closed() -> None:
    """Stable linkage ignores display-name changes while ambiguous legacy names do not."""

    bundle = _duplicate_name_bundle()

    renamed = _charge_association(
        bundle,
        "old-charge-name.pdf",
        evidence_refs=(
            EvidenceProvenance(
                source_document="old-charge-name.pdf",
                source_document_id="charge-approved-id",
            ),
        ),
    )
    ambiguous_legacy = _charge_association(bundle, "charges.pdf")

    assert renamed.status == "linked"
    assert ambiguous_legacy.status == "review_required"
    assert "ambiguous" in ambiguous_legacy.reason.casefold()


def test_tariff_conflict_scope_does_not_borrow_duplicate_filename_link() -> None:
    """A lower-authority source keeps its own type and link decision by stable ID."""

    duplicate_name = "evidence.pdf"
    lower_authority = _fact(
        "goods.document_hs_code",
        "39012090",
        source_document=duplicate_name,
        source_document_id="customs-output-id",
        category=DeclarationFactCategory.GOODS,
    )
    packing = _fact(
        "goods.document_hs_code",
        "39172110",
        source_document="packing.pdf",
        source_document_id="packing-id",
        category=DeclarationFactCategory.GOODS,
    )
    facts = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(lines=[DeclarationGoodsLine(line_id="line-1", hs_code=lower_authority)]),
        alternatives=[packing],
    )
    records = [
        DocumentRecord(
            document_id="customs-output-id",
            filename=duplicate_name,
            document_type=DocumentType.CUSTOMS_DECLARATION,
        ),
        DocumentRecord(
            document_id="approved-bol-id",
            filename=duplicate_name,
            document_type=DocumentType.BILL_OF_LADING,
        ),
        DocumentRecord(
            document_id="packing-id",
            filename="packing.pdf",
            document_type=DocumentType.PACKING_LIST,
        ),
    ]

    conflicts = ReconcilerConflictMixin()._detect_classification_code_conflicts(
        facts,
        document_records=records,
        entity_links=[_approved_link("approved-bol-id", "invoice-id")],
    )

    assert conflicts == []


def test_tariff_record_resolution_rejects_cross_record_document_and_segment_ids() -> None:
    """Conflicting stable identifiers on one anchor remain review-only."""

    record_a = DocumentRecord(
        document_id="document-a",
        segment_id="segment-a",
        filename="evidence.pdf",
        document_type=DocumentType.BILL_OF_LADING,
    )
    record_b = DocumentRecord(
        document_id="document-b",
        segment_id="segment-b",
        filename="evidence.pdf",
        document_type=DocumentType.PACKING_LIST,
    )
    fact = _fact(
        "goods.document_hs_code",
        "39012090",
        source_document="evidence.pdf",
        source_document_id="document-a",
        category=DeclarationFactCategory.GOODS,
    )
    fact.anchors[0].source_segment_id = "segment-b"
    mixin = ReconcilerConflictMixin()
    records = [record_a, record_b]

    resolved = mixin._classification_record_for_fact(
        fact,
        records_by_id=mixin._records_by_stable_id(records),
        records_by_name=mixin._records_by_display_name(records),
    )

    assert resolved is None


def test_transport_route_legs_group_duplicate_names_by_stable_id() -> None:
    """Two uploaded route documents remain distinct despite identical filenames."""

    selected = TransportDeclarationFacts(
        mode=_fact(
            "transport.mode",
            "sea",
            source_document="transport.pdf",
            source_document_id="sea-leg-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
        route_from=_fact(
            "transport.route_from",
            "Shanghai",
            source_document="transport.pdf",
            source_document_id="sea-leg-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
        route_to=_fact(
            "transport.route_to",
            "Varna",
            source_document="transport.pdf",
            source_document_id="sea-leg-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
    )
    alternatives = [
        _fact(
            "transport.mode",
            "road",
            source_document="transport.pdf",
            source_document_id="road-leg-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
        _fact(
            "transport.route_from",
            "Varna",
            source_document="transport.pdf",
            source_document_id="road-leg-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
        _fact(
            "transport.route_to",
            "Sofia",
            source_document="transport.pdf",
            source_document_id="road-leg-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
    ]
    bundle = DocumentBundle(
        bundle_id="route-packet",
        declaration_facts=DeclarationFactBundle(
            transport=selected,
            alternatives=alternatives,
        ),
    )

    legs = transport_route_legs_from_bundle(bundle)

    assert len(legs) == 2
    assert {(leg.origin, leg.destination) for leg in legs} == {
        ("Shanghai", "Varna"),
        ("Varna", "Sofia"),
    }


def test_route_source_identity_rejects_unknown_and_conflicting_stable_ids() -> None:
    """Unknown or multi-source route facts remain review-only."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                document_id="known-id",
                segment_id="known-segment-id",
                filename="route.pdf",
                document_type=DocumentType.BILL_OF_LADING,
            ),
            DocumentRecord(
                document_id="other-id",
                filename="route-2.pdf",
                document_type=DocumentType.CMR,
            ),
        ]
    )
    unknown = _fact(
        "transport.route_from",
        "Shanghai",
        source_document="route.pdf",
        source_document_id="missing-id",
        category=DeclarationFactCategory.TRANSPORT,
    )
    conflicting = _fact(
        "transport.route_from",
        "Shanghai",
        source_document="route.pdf",
        source_document_id="known-id",
        category=DeclarationFactCategory.TRANSPORT,
    )
    conflicting.anchors.append(
        DeclarationSourceAnchor(
            source_document="route-2.pdf",
            source_document_id="other-id",
            field_path="transport.route_from",
            excerpt="Varna",
        )
    )
    same_record_ids = _fact(
        "transport.route_from",
        "Shanghai",
        source_document="route.pdf",
        source_document_id="known-id",
        category=DeclarationFactCategory.TRANSPORT,
    )
    same_record_ids.anchors[0].source_segment_id = "known-segment-id"

    assert _fact_source_identity_for_bundle(bundle, unknown) == ""
    assert _fact_source_identity_for_bundle(bundle, conflicting) == ""
    assert _fact_source_identity_for_bundle(bundle, same_record_ids) == "known-id"


def test_route_facts_require_approved_transport_or_valuation_link() -> None:
    """Candidate shipment linkage cannot auto-promote route facts."""

    transport = TransportDeclarationFacts(
        mode=_fact(
            "transport.mode",
            "sea",
            source_document="bill_of_lading.pdf",
            source_document_id="bol-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
        route_from=_fact(
            "transport.route_from",
            "Shanghai",
            source_document="bill_of_lading.pdf",
            source_document_id="bol-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
        route_to=_fact(
            "transport.route_to",
            "Varna",
            source_document="bill_of_lading.pdf",
            source_document_id="bol-id",
            category=DeclarationFactCategory.TRANSPORT,
        ),
    )
    records = [
        DocumentRecord(
            document_id="invoice-id",
            filename="invoice.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            document_id="bol-id",
            filename="bill_of_lading.pdf",
            document_type=DocumentType.BILL_OF_LADING,
            role=DocumentRole.SUPPORTING_TRANSPORT,
        ),
    ]
    entities = tuple(
        GraphEntity(
            entity_id=record.document_id,
            entity_type=GraphEntityType.DOCUMENT,
            source_document_id=record.document_id,
        )
        for record in records
    )
    candidate_link = EntityGraphLink(
        link_id="candidate-route-link",
        source_entity_id="bol-id",
        target_entity_id="invoice-id",
        link_type="supports_transaction",
        confidence=Decimal("0.8"),
        decision=LinkDecision.CANDIDATE,
        usable_for=("transport", "valuation"),
    )
    approved_link = _approved_link("bol-id", "invoice-id").model_copy(update={"usable_for": ("transport", "valuation")})

    def packet(link: EntityGraphLink) -> DocumentBundle:
        return DocumentBundle(
            documents=records,
            primary_goods_document="invoice.pdf",
            primary_goods_document_id="invoice-id",
            declaration_facts=DeclarationFactBundle(transport=transport.model_copy(deep=True)),
            entity_graph=PacketEntityGraph(
                packet_id="route-packet",
                entities=entities,
                links=(link,),
            ),
        )

    assert transport_route_legs_from_bundle(packet(candidate_link)) == []
    approved_legs = transport_route_legs_from_bundle(packet(approved_link))
    assert [(leg.origin, leg.destination) for leg in approved_legs] == [("Shanghai", "Varna")]

    filename_only_packet = packet(approved_link)
    for fact in filename_only_packet.declaration_facts.transport.facts():
        for anchor in fact.anchors:
            anchor.source_document_id = ""
            anchor.source_segment_id = ""
    assert transport_route_legs_from_bundle(filename_only_packet) == []

    explicit = ShipmentRouteLeg(
        leg_id="explicit-sea-leg",
        sequence=1,
        mode="sea",
        origin="Shanghai",
        destination="Varna",
        evidence=[
            EvidenceProvenance(
                source_document="bill_of_lading.pdf",
                source_document_id="bol-id",
            )
        ],
    )
    candidate_packet = packet(candidate_link)
    candidate_packet.declaration_facts.transport.route_legs = [explicit]
    approved_packet = packet(approved_link)
    approved_packet.declaration_facts.transport.route_legs = [explicit]
    reviewer_packet = packet(candidate_link)
    reviewer_packet.declaration_facts.transport.route_legs = [explicit.model_copy(update={"evidence": []})]

    assert transport_route_legs_from_bundle(candidate_packet) == []
    assert [leg.leg_id for leg in transport_route_legs_from_bundle(approved_packet)] == ["explicit-sea-leg"]
    assert [leg.leg_id for leg in transport_route_legs_from_bundle(reviewer_packet)] == ["explicit-sea-leg"]
