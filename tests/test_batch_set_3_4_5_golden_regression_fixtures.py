"""Golden regression fixtures for SET_3, SET_4, and SET_5 batch failures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel, Field

from customs_assistant.audit_pack.export import (
    build_batch_audit_pack_export,
    build_declaration_draft_from_batch,
)
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
    GoodsDeclarationFacts,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "batch"
CASE_IDS = ("set3_manual", "set4_efatura", "set5_real")

ModelT = TypeVar("ModelT", bound=BaseModel)


class ExpectedBoundary(BaseModel):
    """Expected declaration-line boundary for one fixture case.

    Args:
        primary_description: The only product line expected downstream.
        primary_invoice_value: Value text expected on the primary goods line.
        currency: Monetary currency expected for the primary goods line.
        forbidden_descriptions: Spurious lines that must not reach declaration export.
        forbidden_currency_tokens: Mass/unit tokens forbidden as value currencies.
    """

    primary_description: str
    primary_invoice_value: str
    currency: str
    forbidden_descriptions: list[str] = Field(default_factory=list)
    forbidden_currency_tokens: list[str] = Field(default_factory=list)


class GoodsLineFixture(BaseModel):
    """Compact source goods line used to build a declaration fact bundle.

    Args:
        line_id: Stable source goods-line identifier.
        description: Extracted goods description.
        quantity: Extracted quantity text, when present.
        unit: Extracted quantity unit, when present.
        value: Extracted goods value text, when present.
        currency: Extracted value currency token, when present.
        hs_code: Source HS/CN/TARIC code, when present.
        source_document: Source document identifier.
        source_excerpt: Source OCR excerpt for provenance.
    """

    line_id: str
    description: str
    quantity: str | None = None
    unit: str | None = None
    value: str | None = None
    currency: str | None = None
    hs_code: str | None = None
    source_document: str
    source_excerpt: str


class KnownBadExportLine(BaseModel):
    """Known-bad declaration line copied from the audit pack.

    Args:
        description: Bad exported goods description.
        commodity_code: Bad or selected commodity code.
        invoice_value: Exported invoice value text.
        currency: Exported value currency.
        customs_value_eur: Exported customs value in EUR.
        quantity: Optional exported quantity.
        unit: Optional exported quantity unit.
    """

    description: str
    commodity_code: str
    invoice_value: str
    currency: str
    customs_value_eur: str
    quantity: str | None = None
    unit: str | None = None


class SourceBoundaryFixture(BaseModel):
    """Fixture envelope for SET source-boundary regression tests.

    Args:
        case_id: Stable fixture case identifier.
        schema_version: Fixture schema version.
        source_audit_pack: Source audit pack path for traceability.
        primary_goods_document: Authoritative commercial invoice document.
        source_document_types: Source document-type map.
        expected: Expected normalized declaration boundary.
        known_bad_export_lines: Bad audit-pack output retained for regression context.
        normalized_fact_lines: Compact goods facts fed into the deterministic boundary.
        commercial_invoice_ocr: Optional reviewed OCR text for end-to-end extraction.
    """

    case_id: str
    schema_version: int
    source_audit_pack: str
    primary_goods_document: str
    source_document_types: dict[str, DocumentType]
    expected: ExpectedBoundary
    known_bad_export_lines: list[KnownBadExportLine]
    normalized_fact_lines: list[GoodsLineFixture]
    commercial_invoice_ocr: str | None = None


class TriageSnippetFixture(BaseModel):
    """One deterministic document-triage text fixture.

    Args:
        id: Stable snippet identifier.
        filename: Source filename.
        page_number: One-based source page.
        expected_document_type: Expected document type.
        expected_role: Expected downstream role.
        text: Sanitized OCR text.
        expected_party_field: Optional party fact key expected from reconciliation.
    """

    id: str
    filename: str
    page_number: int
    expected_document_type: DocumentType
    expected_role: DocumentRole
    text: str
    expected_party_field: str | None = None


class TriageFixture(BaseModel):
    """Document-triage fixture envelope."""

    case_id: str
    schema_version: int
    snippets: list[TriageSnippetFixture]


def _load_model(path: Path, model_type: type[ModelT]) -> ModelT:
    """Load a JSON fixture into a Pydantic model.

    Args:
        path: Fixture JSON path.
        model_type: Pydantic model type to validate.

    Returns:
        Validated fixture model.
    """

    return model_type.model_validate(json.loads(path.read_text(encoding="utf-8")))


def _load_source_boundary(case_id: str) -> SourceBoundaryFixture:
    """Load a SET source-boundary fixture by case ID."""

    return _load_model(
        FIXTURE_ROOT / case_id / "source_boundary.json",
        SourceBoundaryFixture,
    )


def _fact(
    key: str,
    value: str,
    *,
    line: GoodsLineFixture,
    field_path: str | None = None,
    category: DeclarationFactCategory = DeclarationFactCategory.GOODS,
) -> DeclarationFact:
    """Build one declaration fact from a compact fixture line.

    Args:
        key: Stable declaration fact key.
        value: Fact value text.
        line: Source compact line fixture.
        field_path: Optional source field path.
        category: Declaration fact category.

    Returns:
        Declaration fact with source provenance.
    """

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=line.source_document,
                source_type="fixture",
                field_path=field_path or key,
                excerpt=line.source_excerpt,
                page_number=1,
                confidence=0.9,
            )
        ],
    )


def _fact_bundle(fixture: SourceBoundaryFixture) -> DeclarationFactBundle:
    """Build a declaration fact bundle from a source-boundary fixture.

    Args:
        fixture: Fixture containing compact source goods lines.

    Returns:
        Declaration fact bundle for deterministic normalization.
    """

    goods_lines: list[DeclarationGoodsLine] = []
    for line in fixture.normalized_fact_lines:
        goods_lines.append(
            DeclarationGoodsLine(
                line_id=line.line_id,
                description=_fact("goods.description", line.description, line=line),
                quantity=(
                    _fact("goods.quantity", line.quantity, line=line)
                    if line.quantity is not None
                    else None
                ),
                unit=_fact("goods.unit", line.unit, line=line) if line.unit else None,
                value=(
                    _fact("goods.value", line.value, line=line)
                    if line.value is not None
                    else None
                ),
                currency=(
                    _fact("goods.currency", line.currency, line=line)
                    if line.currency is not None
                    else None
                ),
                hs_code=(
                    _fact("goods.hs_code", line.hs_code, line=line)
                    if line.hs_code is not None
                    else None
                ),
                source_document_type=fixture.source_document_types.get(
                    line.source_document,
                    DocumentType.UNKNOWN,
                ),
            )
        )
    return DeclarationFactBundle(goods=GoodsDeclarationFacts(lines=goods_lines))


def _normalize_fixture(fixture: SourceBoundaryFixture):
    """Normalize declaration lines for one source-boundary fixture."""

    return normalize_declaration_lines(
        _fact_bundle(fixture),
        source_document_types=fixture.source_document_types,
        primary_goods_document=fixture.primary_goods_document,
    )


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_set_fixtures_capture_known_bad_audit_pack_lines(case_id: str) -> None:
    """Fixture context should retain the bad audit rows that motivated the test."""

    fixture = _load_source_boundary(case_id)
    bad_descriptions = {line.description for line in fixture.known_bad_export_lines}

    assert fixture.source_audit_pack.endswith(".json")
    assert fixture.expected.primary_description in {
        line.description for line in fixture.normalized_fact_lines
    }
    assert (
        fixture.expected.primary_description in bad_descriptions
        or set(fixture.expected.forbidden_descriptions) & bad_descriptions
    )
    assert any(
        line.currency in fixture.expected.forbidden_currency_tokens
        or (line.unit or "") in fixture.expected.forbidden_currency_tokens
        or line.customs_value_eur == "0.0"
        for line in fixture.known_bad_export_lines
    )


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_set_fixtures_normalize_to_one_primary_pvc_line(case_id: str) -> None:
    """SET_3/4/5 downstream facts should produce one PVC declaration line."""

    fixture = _load_source_boundary(case_id)
    result = _normalize_fixture(fixture)
    descriptions = [line.description for line in result.lines]

    assert descriptions == [fixture.expected.primary_description]
    assert result.lines[0].value == fixture.expected.primary_invoice_value
    assert result.lines[0].currency == fixture.expected.currency
    assert not set(descriptions) & set(fixture.expected.forbidden_descriptions)
    assert all(
        line.currency not in fixture.expected.forbidden_currency_tokens
        for line in result.lines
    )


def test_set4_reviewed_invoice_ocr_normalizes_to_primary_pvc_line() -> None:
    """SET_4 reviewed invoice OCR should not export footer or weight rows."""

    fixture = _load_source_boundary("set4_efatura")
    assert fixture.commercial_invoice_ocr is not None
    bundle = DocumentReconciler().reconcile_text(
        fixture.commercial_invoice_ocr,
        filename=fixture.primary_goods_document,
        source_type="ocr_verified",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types=fixture.source_document_types,
        primary_goods_document=fixture.primary_goods_document,
    )

    descriptions = [line.description for line in result.lines]
    assert descriptions == [fixture.expected.primary_description]
    assert not set(descriptions) & set(fixture.expected.forbidden_descriptions)
    assert {line.currency for line in result.lines}.isdisjoint(
        fixture.expected.forbidden_currency_tokens
    )


def test_mass_units_are_not_exported_as_goods_value_currency() -> None:
    """Audit-pack draft export should reject mass units as monetary currency."""

    batch = BatchJob(
        job_id="ticket-330-currency",
        filename="set3.csv",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="NET",
                invoice_value=22500.0,
                currency="KGS",
                quantity=500.0,
                unit="KGS",
                customs_value=0.0,
                valuation_method_used="Requires More Information",
                status=ItemStatus.REQUIRES_INPUT,
            )
        ],
    )

    draft = build_declaration_draft_from_batch(batch=batch)
    value = draft.lines[0].goods.value

    assert value.currency is None
    assert value.customs_value_eur is None


def test_incomplete_valuation_does_not_export_zero_customs_value_eur() -> None:
    """Incomplete valuation should not serialize a misleading 0.0 customs value."""

    batch = BatchJob(
        job_id="ticket-330-incomplete-valuation",
        filename="set4.csv",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="PVC INOVYN 267RD",
                taric_code="3904100015",
                invoice_value=20700.0,
                currency="EUR",
                customs_value=0.0,
                valuation_method_used="Requires More Information",
                status=ItemStatus.REQUIRES_INPUT,
            )
        ],
    )

    draft = build_declaration_draft_from_batch(batch=batch)
    export = build_batch_audit_pack_export(batch=batch)

    assert draft.lines[0].goods.value.currency == "EUR"
    assert draft.lines[0].goods.value.customs_value_eur is None
    assert "Customs value: 0.0 EUR" not in export.markdown
    assert export.line_summaries[0].valuation_status == "requires_more_information"
    assert "freight_to_eu_border" in export.line_summaries[0].valuation_blocking_reasons
    assert any(
        "Customs value: not calculated" in line
        for line in export.line_summaries[0].valuation_summary
    )


@pytest.mark.asyncio
async def test_set4_triage_snippets_keep_document_types_and_party_context() -> None:
    """A.TR instructions stay review-only while BG declarations keep their type."""

    fixture = _load_model(
        FIXTURE_ROOT / "set4_efatura" / "document_triage.json",
        TriageFixture,
    )
    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    for snippet in fixture.snippets:
        decision = await classifier.classify_document(
            snippet.text,
            filename=snippet.filename,
            page_number=snippet.page_number,
        )
        assert decision.document_type == snippet.expected_document_type
        assert decision.document_type is not DocumentType.UNKNOWN
        assert decision.role == snippet.expected_role

        if snippet.expected_party_field is not None:
            bundle = DocumentReconciler().reconcile_text(
                snippet.text,
                filename=snippet.filename,
                source_type="ocr_verified",
                document_type_override=snippet.expected_document_type,
            )
            party_facts = bundle.declaration_facts.parties.facts()
            assert {fact.key for fact in party_facts} >= {snippet.expected_party_field}
            assert all(fact.anchors for fact in party_facts)
