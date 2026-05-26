# ruff: noqa: RUF001
"""P0/P1 global regression suite closure gate."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from customs_assistant.batch.chunker import DocumentChunker
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
)
from customs_assistant.batch.models import PageInfo
from customs_assistant.core.audit_evidence import (
    AuditClassificationReasoning,
    AuditEvidenceProvenance,
    AuditLineageReference,
    AuditOriginQualification,
    AuditSourceExcerpt,
    AuditSubject,
    AuditValuationMethod,
    build_audit_evidence_pack,
)
from customs_assistant.observability import metrics_registry
from customs_assistant.origin.deterministic_evaluator import (
    CumulationClaim,
    DeterministicOriginEvaluationRequest,
    DeterministicOriginStatus,
    MaterialOriginStatus,
    OriginMaterial,
    PsrCriterionType,
    evaluate_origin_deterministically,
)
from customs_assistant.origin.non_preferential_lite import determine_non_preferential_origin
from customs_assistant.origin.rules_data import CumulationType
from customs_assistant.valuation.apportionment import allocate_largest_remainder
from customs_assistant.valuation.method_d import select_greatest_aggregate_quantity
from customs_assistant.valuation.models import DeductiveValueInput, EUResaleData

pytestmark = pytest.mark.global_regression

MANIFEST_PATH = Path("tests/fixtures/golden/p0_p1_global_regression_suite.json")
REQUIRED_CASES_BY_CATEGORY: dict[str, set[str]] = {
    "multilingual_document_corpus": {
        "doc-invoice-bg",
        "doc-invoice-en",
        "doc-invoice-de",
        "doc-invoice-fr",
        "doc-invoice-it",
        "doc-invoice-ro",
        "doc-cmr-bg",
        "doc-cmr-en",
        "doc-packing-list",
        "doc-proof-origin",
    },
    "classification_golden_set": {
        "cls-gir-3b-composite",
        "cls-conflicting-btis",
        "cls-cn-multiple-taric-children",
        "cls-residual-90-tempting-wrong",
    },
    "origin_golden_set": {
        "orig-textile-annex-22-01-nonpref-guard",
        "orig-maxnom-boundary",
        "orig-textile-weight-vs-value-tolerance",
        "orig-agricultural-tolerance-exception",
        "orig-cumulation-missing-supplier-declaration",
    },
    "valuation_golden_set": {
        "val-ddp-reverse",
        "val-missing-country-blocks-method-b-c",
        "val-method-d-greatest-aggregate-quantity",
        "val-multiline-apportionment-cent-reconciliation",
    },
    "batch_bundle_golden_set": {
        "batch-ci-packing-cmr-origin-proof",
        "batch-conflicting-origin-invoice-vs-proof",
        "batch-multiple-invoice-numbers-proforma-final",
        "batch-upload-order-randomized-stable",
    },
    "ocr_chunking_golden_set": {
        "ocr-large-50-line-invoice",
        "ocr-mistral-failure-pypdf-fallback",
        "ocr-low-confidence-page-warning",
        "ocr-oversized-page-chunk-warning",
    },
    "audit_pack_regression": {
        "audit-final-decision-lineage-source-warning-pack",
    },
}


class GlobalRegressionCase(BaseModel):
    """One closure-gate regression case.

    Args:
        case_id: Stable case identifier.
        domain: Affected customs domain.
        fixture_ref: Inline, hash-only, or local fixture reference.
        scenario: Human-readable scenario protected by this case.
        pytest_nodeids: Pytest node IDs or files that execute the contract.
        required_assertions: Observable assertions required for closure.
    """

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=1)
    domain: Literal["classification", "origin", "valuation", "batch", "audit"]
    fixture_ref: str = Field(min_length=1)
    scenario: str = Field(min_length=1)
    pytest_nodeids: tuple[str, ...] = Field(min_length=1)
    required_assertions: tuple[str, ...] = Field(min_length=1)

    @field_validator("fixture_ref")
    @classmethod
    def _fixture_ref_has_known_scheme(cls, value: str) -> str:
        """Validate manifest fixture references.

        Args:
            value: Fixture reference value.

        Returns:
            Validated fixture reference.

        Raises:
            ValueError: If the fixture reference scheme is not supported.
        """

        if not value.startswith(("inline:", "hash:", "path:")):
            raise ValueError("fixture_ref must use inline:, hash:, or path:")
        return value


class GlobalRegressionCategory(BaseModel):
    """A named group of closure-gate regression cases.

    Args:
        category_id: Required category identifier.
        cases: Cases contained in the category.
    """

    model_config = ConfigDict(extra="forbid")

    category_id: str = Field(min_length=1)
    cases: tuple[GlobalRegressionCase, ...] = Field(min_length=1)


class GlobalRegressionSuite(BaseModel):
    """Top-level P0/P1 regression suite manifest.

    Args:
        suite_id: Stable suite identifier.
        schema_version: Manifest schema version.
        required_before_closing: Ticket priorities gated by this suite.
        default_command: Command maintainers can use to run the suite.
        categories: Regression categories and cases.
    """

    model_config = ConfigDict(extra="forbid")

    suite_id: str
    schema_version: str
    required_before_closing: tuple[Literal["P0", "P1"], ...]
    default_command: str
    categories: tuple[GlobalRegressionCategory, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_unique_case_ids(self) -> GlobalRegressionSuite:
        """Reject duplicate case IDs across categories."""

        case_ids = [case.case_id for category in self.categories for case in category.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("global regression case IDs must be unique")
        return self


def _load_suite() -> GlobalRegressionSuite:
    """Load the P0/P1 global regression manifest."""

    return GlobalRegressionSuite.model_validate_json(MANIFEST_PATH.read_text(encoding="utf-8"))


def _origin_material(
    hs_code: str,
    *,
    value: str | None = None,
    weight_kg: str | None = None,
    origin_status: MaterialOriginStatus = MaterialOriginStatus.NON_ORIGINATING,
    origin_country: str | None = None,
    description: str = "component",
) -> OriginMaterial:
    """Build an origin material for deterministic golden checks."""

    return OriginMaterial(
        hs_code=hs_code,
        description=description,
        value=Decimal(value) if value is not None else None,
        weight_kg=Decimal(weight_kg) if weight_kg is not None else None,
        origin_status=origin_status,
        origin_country=origin_country,
    )


def test_global_regression_suite_manifest_covers_required_p0_p1_cases() -> None:
    """The closure-gate manifest names every required P0/P1 global case."""

    suite = _load_suite()
    cases_by_category = {
        category.category_id: {case.case_id for case in category.cases}
        for category in suite.categories
    }

    assert suite.suite_id == "p0-p1-global-regression-suite"
    assert suite.required_before_closing == ("P0", "P1")
    assert suite.default_command == "pytest -m global_regression"
    assert cases_by_category == REQUIRED_CASES_BY_CATEGORY


def test_global_regression_suite_cases_point_to_runnable_pytest_contracts() -> None:
    """Every manifest case has runnable pytest references and explicit assertions."""

    suite = _load_suite()
    for category in suite.categories:
        for case in category.cases:
            assert case.scenario.endswith(".")
            assert all(assertion.strip() for assertion in case.required_assertions)
            for nodeid in case.pytest_nodeids:
                path_text = nodeid.split("::", maxsplit=1)[0]
                assert path_text.startswith("tests/")
                assert Path(path_text).exists(), path_text


@pytest.mark.asyncio
async def test_global_multilingual_document_corpus_executes() -> None:
    """The requested multilingual invoice, CMR, packing, and origin-proof corpus runs locally."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    invoice_texts: dict[str, str] = {
        "bg": "Фактура\nПродавач: A\nКупувач: B\nОписание Количество Цена Обща сума\nСтоки 1 10.00 EUR\nОбща сума: 10.00 EUR",
        "en": "Commercial Invoice\nSeller: A\nBuyer: B\nDescription Quantity Unit Price Total\nGoods 1 10.00 EUR\nInvoice Total: 10.00 EUR",
        "de": "Handelsrechnung\nVerkaeufer: A\nKaeufer: B\nBeschreibung Menge Einzelpreis Gesamtpreis\nWare 1 10.00 EUR",
        "fr": "Facture commerciale\nVendeur: A\nAcheteur: B\nDescription Quantite Prix unitaire Total\nMarchandise 1 10.00 EUR",
        "it": "Fattura commerciale\nVenditore: A\nAcquirente: B\nDescrizione Quantita Prezzo unitario Totale\nMerce 1 10.00 EUR",
        "ro": "Factura comerciala\nVanzator: A\nCumparator: B\nDescriere Cantitate Pret unitar Total\nMarfa 1 10.00 EUR",
    }
    cmr_texts: dict[str, str] = {
        "bg": "CMR товарителница\nПревозвач: A\nОт: София\nДо: Виена\nКамион: CB1234AB",
        "en": "CMR Road Consignment Note\nCarrier: A\nFrom: Sofia\nTo: Vienna\nTruck: CB1234AB",
    }

    for language_code, text in invoice_texts.items():
        invoice = await classifier.classify_document(text, filename=f"{language_code}_invoice.txt")
        assert invoice.document_type == DocumentType.COMMERCIAL_INVOICE
        assert invoice.document_type != DocumentType.UNKNOWN

    for language_code, text in cmr_texts.items():
        transport = await classifier.classify_document(text, filename=f"{language_code}_cmr.txt")
        assert transport.document_type in {
            DocumentType.CMR,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.FREIGHT_INVOICE,
        }
        assert transport.role == DocumentRole.SUPPORTING_TRANSPORT

    packing_bundle = DocumentReconciler().reconcile_text(
        "Packing List\nProduct Widgets\nPackage count: 20 cartons\nGross weight: 100 KG",
        filename="packing_list.pdf",
    )
    proof_bundle = DocumentReconciler().reconcile_text(
        "Movement Certificate EUR.1\nCountry of origin: Norway\nCountry of dispatch: Norway",
        filename="eur1.pdf",
    )

    assert packing_bundle.documents[0].document_type == DocumentType.PACKING_LIST
    assert packing_bundle.declaration_facts.packages.package_count is not None
    assert proof_bundle.documents[0].document_type == DocumentType.PROOF_OF_ORIGIN
    assert proof_bundle.origin_evidence.proof_type is not None
    assert proof_bundle.origin_evidence.proof_type.value == "EUR.1"


@pytest.mark.asyncio
async def test_global_origin_golden_set_executes() -> None:
    """The required origin edge cases run without live LLM or external APIs."""

    mock_llm = AsyncMock()
    mock_llm.generate = AsyncMock(
        return_value="""{
            "origin_country": "DE",
            "origin_country_name": "Germany",
            "rule_applied": "Art. 60 - last substantial processing",
            "processing_assessment": "The final processing is substantial.",
            "is_substantial": true,
            "confidence": "high",
            "confidence_reasoning": "Manufacturing evidence is complete.",
            "explanation": "Germany is the non-preferential origin.",
            "art_61_check": "No minimal operation identified."
        }"""
    )
    with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
        annex = await determine_non_preferential_origin(
            product_description="Men's cotton shirt",
            hs_code="6205200000",
            manufacturing_description="Cutting and sewing in Germany from imported fabric.",
            source_country="CN",
        )

    assert annex.annex_22_01_check == "applicable_list_rule_required"
    assert annex.manual_review_required is True
    assert annex.confidence != "high"

    max_nom = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="MaxNOM 40 % (EXW).",
            product_value=Decimal("100"),
            materials=[_origin_material("850120", value="40")],
            manufacturing_operations=["substantial production"],
        )
    )
    max_nom_check = next(check for check in max_nom.criterion_results if check.criterion_type == PsrCriterionType.MAX_NOM)
    assert max_nom.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert max_nom_check.reason_code == "threshold_boundary_manual_review"

    textile_value = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="610910",
            rule_text="CTH.",
            tolerance_percent=Decimal("10"),
            tolerance_basis="value_exw",
            product_value=Decimal("100"),
            materials=[_origin_material("610990", value="5", description="non-originating shirt panel")],
            manufacturing_operations=["substantial sewing"],
        )
    )
    textile_value_check = next(
        check for check in textile_value.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert textile_value.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert textile_value_check.reason_code == "textile_chapter_requires_weight_tolerance"

    textile_weight = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="620130",
            rule_text="Manufacture from yarn.",
            agreement_slug="uk_eu",
            total_weight_kg=Decimal("10"),
            materials=[_origin_material("540761", weight_kg="0.6", description="non-originating fabric")],
            manufacturing_operations=["cut and sewn from fabric"],
        )
    )
    assert textile_weight.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert textile_weight.tolerance_applied is True

    agricultural = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="200190",
            rule_text="Manufacture from fresh vegetables. Tolerance 10%.",
            agreement_slug="uk_eu",
            tolerance_percent=Decimal("10"),
            product_value=Decimal("100"),
            materials=[_origin_material("080810", value="5", description="non-originating apples")],
            manufacturing_operations=["substantial processing"],
        )
    )
    agricultural_check = next(
        check for check in agricultural.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert agricultural.status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY
    assert agricultural_check.reason_code == "agricultural_tolerance_same_heading_only"

    cumulation = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH.",
            agreement_slug="uk_eu",
            materials=[
                _origin_material(
                    "850120",
                    origin_status=MaterialOriginStatus.CUMULATED,
                    origin_country="United Kingdom",
                    description="UK motor component",
                )
            ],
            manufacturing_operations=["substantial production"],
            cumulation=CumulationClaim(
                applied=True,
                cumulation_type=CumulationType.BILATERAL,
                supplier_declarations_available=False,
            ),
        )
    )
    assert cumulation.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert "supplier declarations for cumulated materials" in cumulation.missing_information


def test_global_valuation_golden_set_executes() -> None:
    """Method D and exact-cent apportionment regressions execute as part of the closure gate."""

    selection = select_greatest_aggregate_quantity(
        DeductiveValueInput(
            resale_data=[
                EUResaleData(
                    unit_price=Decimal("80"),
                    quantity_sold=Decimal("100"),
                    sale_date=date(2026, 5, 1),
                    buyer_related=True,
                ),
                EUResaleData(unit_price=Decimal("120"), quantity_sold=Decimal("10"), sale_date=date(2026, 5, 2)),
                EUResaleData(unit_price=Decimal("100"), quantity_sold=Decimal("40"), sale_date=date(2026, 5, 3)),
            ],
        )
    )
    selected_rows = [row for row in selection.price_levels if row.selected]
    allocations = allocate_largest_remainder(
        [Decimal("1"), Decimal("1"), Decimal("1")],
        Decimal("0.01"),
    )
    freight_allocations = allocate_largest_remainder(
        [Decimal("40"), Decimal("30"), Decimal("30")],
        Decimal("10.00"),
    )

    assert selection.selected_unit_price == Decimal("100")
    assert selection.selected_aggregate_quantity == Decimal("40")
    assert selected_rows == [selection.price_levels[0]]
    assert all(row.unit_price != Decimal("80") for row in selection.price_levels)
    assert allocations == [Decimal("0.01"), Decimal("0.00"), Decimal("0.00")]
    assert sum(freight_allocations, Decimal("0")) == Decimal("10.00")


def test_global_batch_bundle_golden_set_executes() -> None:
    """Bundle merging remains stable across CI, packing list, CMR, and proof of origin."""

    documents = [
        DocumentInput(
            filename="commercial_invoice.pdf",
            text="""
            Commercial Invoice
            Invoice Number: INV-FINAL-001
            Product Widgets
            Goods value 100.00 EUR
            Country of origin: China
            """,
            is_primary=True,
        ),
        DocumentInput(
            filename="packing_list.pdf",
            text="Packing List\nProduct Widgets\nPackage count: 20 cartons\nGross weight: 100 KG",
        ),
        DocumentInput(
            filename="cmr.pdf",
            text="CMR Road Consignment Note\nCarrier: Fast Road\nFrom: Sofia\nTo: Vienna\nTruck: CB1234AB",
        ),
        DocumentInput(
            filename="eur1.pdf",
            text="Movement Certificate EUR.1\nCountry of origin: Norway\nCountry of dispatch: Norway",
        ),
    ]
    selected_values: set[tuple[str, str, str]] = set()
    rng = random.Random(20260526)

    for _ in range(20):
        shuffled = list(documents)
        rng.shuffle(shuffled)
        bundle = DocumentReconciler().reconcile_documents(shuffled)
        assert bundle.declaration_facts.invoice.goods_value is not None
        assert bundle.declaration_facts.packages.package_count is not None
        assert bundle.declaration_facts.countries.origin_country is not None
        selected_values.add(
            (
                str(bundle.declaration_facts.invoice.goods_value.value),
                str(bundle.declaration_facts.packages.package_count.value),
                str(bundle.declaration_facts.countries.origin_country.value),
            )
        )
        assert bundle.primary_goods_document == "commercial_invoice.pdf"
        assert {"packing_list.pdf", "cmr.pdf", "eur1.pdf"} <= set(bundle.supporting_documents)
        assert any(conflict.field_key == "country.origin_country" for conflict in bundle.conflicts)

    assert selected_values == {("100.00 EUR", "20", "Norway")}


def test_global_ocr_chunking_golden_set_executes() -> None:
    """Large invoice chunk coverage and oversized-page warning metrics remain deterministic."""

    text = "\f".join(f"Invoice line {index:02d}: widgets quantity 1 value 10.00 EUR" for index in range(1, 51))
    chunker = DocumentChunker(max_chars_per_chunk=400, overlap_pages=0)
    pages = chunker.split_pages(text, source="pypdf")
    chunks = chunker.create_chunks(pages)
    covered_pages = {
        page_num
        for chunk in chunks
        for page_num in range(chunk.start_page, chunk.end_page + 1)
    }

    assert len(pages) == 50
    assert covered_pages == set(range(1, 51))

    metrics_registry.reset()
    oversized_chunker = DocumentChunker(max_chars_per_chunk=100, overlap_pages=0)
    oversized_chunker.create_chunks(
        [
            PageInfo(page_num=1, text="X" * 140, char_count=140, source="pypdf"),
            PageInfo(page_num=2, text="normal page", char_count=11, source="pypdf"),
        ]
    )
    snapshot = metrics_registry.snapshot()
    metrics_registry.reset()

    assert snapshot.counters["chunker.warning_count"] == 1
    assert snapshot.counters["chunker.source.pypdf.chunk_count"] >= 1


def test_global_audit_pack_regression_executes() -> None:
    """Final decisions retain source metadata, lineage, and unresolved warnings."""

    decided_at = datetime(2026, 5, 26, 12, 0, tzinfo=UTC)
    source = AuditSourceExcerpt(
        excerpt_id="src-taric-1",
        source_type="taric",
        title="TARIC measure extract",
        citation="TARIC 8504.40",
        excerpt="Static converters, tariff and measure metadata.",
        corpus_version="taric-2026.05.26",
        retrieved_at=decided_at,
        provenance=(
            AuditEvidenceProvenance(
                provenance_id="prov-taric-1",
                source_type="taric",
                source_reference="taric-fixture",
                captured_at=decided_at,
            ),
        ),
        supports=("cls-global", "orig-global", "val-global"),
    )
    classification = AuditClassificationReasoning(
        decision_id="cls-global",
        taric_code="8504409090",
        description="Static converters",
        confidence="medium",
        reasoning="GIR 1 and GIR 6 support heading 8504.",
        legal_basis=("GIR 1", "GIR 6"),
        source_excerpt_ids=("src-taric-1",),
        unresolved_warnings=("Conflicting persuasive BTI remains unresolved.",),
    )
    origin = AuditOriginQualification(
        decision_id="orig-global",
        hs_code="8504409090",
        agreement="EU-Vietnam FTA",
        status="requires_more_info",
        explanation="Supplier declaration is required before claiming preference.",
        missing_information=("supplier declaration",),
        source_excerpt_ids=("src-taric-1",),
        unresolved_warnings=("Supplier declaration missing.",),
    )
    valuation = AuditValuationMethod(
        decision_id="val-global",
        method_code="A",
        method_name="Transaction Value (Article 70)",
        customs_value=Decimal("1000.00"),
        currency="EUR",
        transaction_value=Decimal("1000.00"),
        source_excerpt_ids=("src-taric-1",),
        unresolved_warnings=("DDP duty deduction not confirmed.",),
    )
    lineage = (
        AuditLineageReference(
            lineage_id="cls-global",
            domain="classification",
            model_provider="openai",
            model_id="gpt-5-mini",
            prompt_sha="abc123def456",
            content_version="taric-2026.05.26",
            decided_at=decided_at,
            source_excerpt_ids=("src-taric-1",),
        ),
        AuditLineageReference(
            lineage_id="orig-global",
            domain="origin",
            parent_lineage_ids=("cls-global",),
            model_provider="anthropic",
            model_id="claude-sonnet-4",
            prompt_sha="def456abc123",
            content_version="evfta-2026.05",
            decided_at=decided_at,
            source_excerpt_ids=("src-taric-1",),
        ),
        AuditLineageReference(
            lineage_id="val-global",
            domain="valuation",
            parent_lineage_ids=("cls-global",),
            model_provider="google",
            model_id="gemini-2.0-flash",
            prompt_sha="789abc123def",
            content_version="taric-2026.05.26",
            decided_at=decided_at,
            source_excerpt_ids=("src-taric-1",),
        ),
    )
    pack = build_audit_evidence_pack(
        subject=AuditSubject(
            subject_id="line-global",
            subject_type="declaration_line",
            display_name="Static converter line",
        ),
        source_excerpts=(source,),
        classification=classification,
        origin=origin,
        valuation=valuation,
        lineage=lineage,
        generated_at=decided_at,
    )

    assert pack.source_excerpts[0].legal_weight == "binding_law"
    assert pack.source_excerpts[0].corpus_version == "taric-2026.05.26"
    assert pack.source_excerpts[0].retrieved_at == decided_at
    assert pack.classification is not None and pack.classification.unresolved_warnings
    assert pack.origin is not None and pack.origin.unresolved_warnings
    assert pack.valuation is not None and pack.valuation.unresolved_warnings
    for lineage_ref in pack.lineage:
        assert lineage_ref.model_provider
        assert lineage_ref.model_id
        assert lineage_ref.prompt_sha
        assert lineage_ref.content_version
        assert lineage_ref.decided_at == decided_at
        assert lineage_ref.source_excerpt_ids == ("src-taric-1",)
