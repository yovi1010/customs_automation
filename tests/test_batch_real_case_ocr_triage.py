"""Golden OCR triage coverage for the audited Batch customs document set."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
)
from tests.fixtures.batch_ocr_customs_case import (
    CaseDocument,
    case_documents,
    document_filename,
    expected_segments,
    expected_type_by_page,
    page_texts,
)


def _role_cases() -> list[object]:
    """Return pytest role-check params for audited fixture segments."""

    params: list[object] = []
    for document in case_documents():
        for segment in expected_segments(document):
            page_range = segment["page_range"]
            params.append(
                pytest.param(
                    document,
                    tuple(page_range),
                    DocumentRole(segment["role"]),
                    id=f"{document_filename(document)}:{'-'.join(str(page) for page in page_range)}",
                )
            )
    return params


@pytest.mark.asyncio
@pytest.mark.parametrize("document", case_documents(), ids=document_filename)
async def test_real_case_page_types_are_deterministic(document: CaseDocument) -> None:
    """Every audited OCR page should classify to its expected document type."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        page_texts(document),
        filename=document_filename(document),
    )

    assert [decision.document_type for decision in result.page_decisions] == expected_type_by_page(
        document
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "document",
    [document for document in case_documents() if len(page_texts(document)) > 1],
    ids=document_filename,
)
async def test_real_case_multi_page_documents_group_into_expected_segments(
    document: CaseDocument,
) -> None:
    """Multi-page audited fixtures should produce stable logical document groups."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        page_texts(document),
        filename=document_filename(document),
    )

    assert [
        (group.page_range, group.document_type)
        for group in result.groups
    ] == [
        (segment["page_range"], DocumentType(segment["document_type"]))
        for segment in expected_segments(document)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("document", "page_range", "expected_role"),
    _role_cases(),
)
async def test_real_case_document_roles_are_not_primary_when_ineligible(
    document: CaseDocument,
    page_range: tuple[int, ...],
    expected_role: DocumentRole,
) -> None:
    """Audited support, service, storage, and helper docs should keep safe roles."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        page_texts(document),
        filename=document_filename(document),
    )
    group = next(group for group in result.groups if tuple(group.page_range) == page_range)

    assert group.role == expected_role


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "document",
    [
        document
        for document in case_documents()
        if document_filename(document)
        in {"custom_import_inv.pdf", "declaration_temp_storage.pdf"}
    ],
    ids=document_filename,
)
async def test_service_and_temporary_storage_documents_cannot_be_primary_goods_invoices(
    document: CaseDocument,
) -> None:
    """Service/customs and temporary-storage docs must not become primary invoices."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        page_texts(document),
        filename=document_filename(document),
    )

    assert result.groups
    for group in result.groups:
        assert group.document_type != DocumentType.COMMERCIAL_INVOICE
        assert group.role != DocumentRole.PRIMARY_GOODS_INVOICE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "document",
    [
        document
        for document in case_documents()
        if document_filename(document) in {"A_TR.pdf", "A_TR_DE.pdf"}
    ],
    ids=document_filename,
)
async def test_atr_documents_never_fall_back_to_generic_origin_types(
    document: CaseDocument,
) -> None:
    """A.TR fixtures must not regress to EUR.1, generic proof, or COO classes."""

    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        page_texts(document)[0],
        filename=document_filename(document),
        page_number=1,
    )

    assert decision.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.document_type not in {
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.CERTIFICATE_OF_ORIGIN,
    }
    assert "eur" not in " ".join(decision.evidence_snippets).casefold()
