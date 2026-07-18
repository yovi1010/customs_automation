"""SET_1-style end-to-end regression for the hardened document-bundle path."""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

import pytest

from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateSource,
    DocumentCodeCandidateExpansion,
)
from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.models import (
    Alternative,
    ClassificationResult,
    ConfidenceLevel,
    EvidenceProvenance,
    Item,
    ValuationResult,
)


class _ValuationInputLike(Protocol):
    """Minimal valuation input contract used by the deterministic fake."""

    base_price: Decimal
    currency: str
    warnings: list[str]


class _UnsafePipeClassifier:
    """Classifier fake that reproduces the unsafe SET_1 pipe interpretation."""

    def __init__(self) -> None:
        """Initialize captured classifier inputs."""

        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Return a deterministic 3917 model result."""

        self.items.append(item)
        return ClassificationResult(
            taric_code="3917211010",
            taric_code_formatted="3917.21.10.10",
            description="Rigid tubes, pipes and hoses of polymers of ethylene",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Unsafe model result based on PIPE wording.",
            reasoning="Model treated goods as finished HDPE pipe.",
            alternatives=[
                Alternative(
                    code="3901200000",
                    description="Generic polyethylene, specific gravity >= 0.94",
                    reason_rejected="Generic placeholder fallback.",
                )
            ],
        )


class _Set1ExpansionProvider:
    """TARIC expansion fake for the document-supplied SET_1 CN code."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand 39012090 to the expected declarable TARIC child."""

        _ = language
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more, other",
                source_document="Bill_of_Landing.pdf",
                confidence=0.95,
            )
        ]


class _FixedValuationProvider:
    """Valuation fake that avoids live valuation and duty dependencies."""

    async def calculate(
        self,
        valuation_input: _ValuationInputLike,
        item_info: object,
    ) -> ValuationResult:
        """Return Method A customs value from the prepared declaration input."""

        _ = item_info
        customs_value = Decimal(str(valuation_input.base_price))
        return ValuationResult(
            transaction_value=customs_value,
            currency=str(valuation_input.currency),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            notes=list(valuation_input.warnings or []),
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            duty_measure_type_id=106,
            duty_measure_description="Customs Union Duty",
            duty_measure_regulation_id="D0142/96",
            duty_measure_valid_from="2006-01-01",
            duty_measure_valid_to="3000-01-01",
            total_landed_cost=customs_value,
        )


@pytest.mark.asyncio
async def test_set1_hardened_document_bundle_preserves_decisive_evidence() -> None:
    """Synthetic SET_1 OCR documents feed the hardened declaration decisions."""

    bundle = _enriched_set1_bundle()

    result = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="set1-hardened-regression"),
        document_bundle=bundle,
        classifier=_UnsafePipeClassifier(),
        document_code_expansion_provider=_Set1ExpansionProvider(),
        valuation_provider=_FixedValuationProvider(),
    )

    assert len(result.normalized_lines) == 1
    line = result.normalized_lines[0]
    evidence = line.classification_evidence
    assert evidence is not None

    document_codes = {code.normalized_code for code in evidence.document_hs_codes}
    assert "39012090" in document_codes
    bill_code = next(
        code
        for code in evidence.document_hs_codes
        if code.source_document == "Bill_of_Landing.pdf" and code.normalized_code == "39012090"
    )
    assert bill_code.usable_for == ["review_only"]
    assert bill_code.evidence_strength == "audit_only"
    assert evidence.density_value == Decimal("0.959")
    assert evidence.finished_article_indicators == []
    assert evidence.primary_form_indicators or evidence.packaging_summary
    presentation_text = " ".join(
        [
            evidence.packaging_summary or "",
            *(indicator.value for indicator in evidence.primary_form_indicators),
        ]
    ).casefold()
    assert "bag" in presentation_text
    assert "pallet" in presentation_text

    workbench = result.classification_workbenches[0]
    selected = next(candidate for candidate in workbench.candidates if candidate.selected)
    assert selected.taric_code == "3917211010"
    assert selected.source is DeclarationClassificationCandidateSource.MODEL_PRIMARY
    assert selected.taric_code != "3901200000"
    assert not any(
        candidate.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
        for candidate in workbench.candidates
    )
    assert workbench.source_hs_code is None
    assert workbench.can_advance_to_taric_enrichment is False
    actions_by_id = {action.action_id: action for action in workbench.review_actions}
    assert "physical_form_conflict" in actions_by_id, (
        [(item.value, item.shipment_match_status, item.usable_for) for item in evidence.primary_form_indicators],
        sorted(actions_by_id),
    )
    physical_form_action = actions_by_id["physical_form_conflict"]
    assert physical_form_action.blocking is True
    assert "primary-form evidence" in physical_form_action.reason
    assert "no linked finished pipe" in physical_form_action.reason

    assert line.origin_country == "DE"
    atr_link = next(link for link in bundle.entity_graph.links if link.source_entity_id == "upload:205")
    assert DocumentEvidenceUse.MOVEMENT.value in atr_link.usable_for
    assert DocumentEvidenceUse.ORIGIN.value not in atr_link.usable_for
    origin_entries = [
        entry
        for entry in result.synthesis.line_summaries[0].evidence_table
        if entry.fact_key == "country.origin_country"
    ]
    assert any(entry.source_document == "certificat_origin.pdf" for entry in origin_entries)
    assert not any(entry.source_document == "A_TR.pdf" for entry in origin_entries)

    assert result.valuation_worksheet is not None
    valuation_line = result.valuation_worksheet.lines[0]
    assert valuation_line.valuation_result.customs_value == Decimal("25712.50")
    assert valuation_line.valuation_input.base_price == Decimal("25712.50")
    no_deduction_warning = "DAP Sofia includes delivery to the named destination"
    assert any(no_deduction_warning in warning for warning in valuation_line.valuation_input.warnings)
    assert not any(
        action.blocking and no_deduction_warning.casefold() in str(action).casefold()
        for action in valuation_line.review_actions
    )

    evidence_text = "\n".join(
        " ".join(
            value
            for value in (
                entry.fact_key,
                entry.value,
                entry.source_document,
                entry.excerpt,
                entry.note,
            )
            if value
        )
        for entry in result.synthesis.line_summaries[0].evidence_table
    )
    assert "39012090" in evidence_text
    assert "0.959" in evidence_text
    assert "bags" in evidence_text
    assert "pallets" in evidence_text
    assert "Germany" in evidence_text
    assert "25712.50" in evidence_text
    assert "EU-Turkiye customs union" in evidence_text
    assert "pending duty" in evidence_text
    assert "0% duty" not in evidence_text
    assert "not proof of product origin" in evidence_text

    assert len(evidence.document_hs_codes) > 0
    assert evidence.density_value is not None
    assert len(evidence.primary_form_indicators) > 0


def _enriched_set1_bundle():
    """Build the synthetic SET_1 bundle with schema evidence, no live OCR/LLM."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(_set1_documents())
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = agent.apply_extraction(
        base_bundle=bundle,
        extraction=_bill_of_lading_extraction(),
        filename="Bill_of_Landing.pdf",
        source_type=DocumentType.BILL_OF_LADING.value,
        schema=get_review_schema(DocumentType.BILL_OF_LADING),
    )
    return agent.apply_extraction(
        base_bundle=bundle,
        extraction=_inspection_extraction(),
        filename="inspection_certificate.pdf",
        source_type=DocumentType.INSPECTION_CERTIFICATE.value,
        schema=get_review_schema(DocumentType.INSPECTION_CERTIFICATE),
    )


def _set1_documents() -> list[DocumentInput]:
    """Return synthetic OCR text for the SET_1 shipment documents."""

    return [
        DocumentInput(
            filename="commercial_invoice.pdf",
            file_id=201,
            text="""
            COMMERCIAL INVOICE
            Invoice No: INV-SET1-2024
            Shipment Ref: SET1-SHIP-2024
            Invoice Date: 09.02.2024
            Seller: Supplier GmbH
            Buyer: Buyer Sofia Ltd
            Incoterms: DAP Sofia
            <table>
              <tr><th>Description</th><th>Quantity</th><th>Unit</th><th>Unit Price</th><th>Amount</th></tr>
              <tr><td>PE - HDPE PIPE - HOSTALEN CRP100 BLACK</td><td>23.375</td><td>MT</td><td>1100.00 EUR</td><td>25712.50 EUR</td></tr>
            </table>
            Total invoice value: 25712.50 EUR
            """,
            is_primary=True,
            confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
            confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            page_range=[1],
        ),
        DocumentInput(
            filename="Bill_of_Landing.pdf",
            file_id=202,
            text="""
            BILL OF LADING
            Invoice No: INV-SET1-2024
            Shipment Ref: SET1-SHIP-2024
            Seller: Supplier GmbH
            Buyer: Buyer Sofia Ltd
            Goods: PE - HDPE PIPE - HOSTALEN CRP100 BLACK HOSTALEN CRP 100 BLACK HDPE poly ethylene compound
            HS-No 39012090
            Packing: 935 bags on 17 pallets
            Net weight: 23,375 kg
            Gross weight: 24,205 kg
            Destination Sofia Bulgaria
            """,
            confirmed_document_type=DocumentType.BILL_OF_LADING,
            confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            page_range=[1],
        ),
        DocumentInput(
            filename="inspection_certificate.pdf",
            file_id=203,
            text="""
            INSPECTION CERTIFICATE
            Invoice No: INV-SET1-2024
            Shipment Ref: SET1-SHIP-2024
            Item: PE - HDPE PIPE - HOSTALEN CRP100 BLACK HOSTALEN CRP 100 BLACK
            Material: HDPE / poly ethylene
            Physical form: polyethylene compound in granules, bags/pallets
            Density 0.959 g/cm3
            Net weight: 23,375 kg
            """,
            confirmed_document_type=DocumentType.INSPECTION_CERTIFICATE,
            confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            page_range=[1],
        ),
        DocumentInput(
            filename="certificat_origin.pdf",
            file_id=204,
            text="""
            CERTIFICATE OF ORIGIN
            Invoice No: INV-SET1-2024
            Shipment Ref: SET1-SHIP-2024
            <table><tr><td>Country of Origin / Pays d'origine / Ursprungsland</td><td>European Union (Germany)</td></tr></table>
            Goods: PE - HDPE PIPE - HOSTALEN CRP100 BLACK HOSTALEN CRP 100 BLACK
            Net weight: 23,375 kg
            """,
            confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
            page_range=[1],
        ),
        DocumentInput(
            filename="A_TR.pdf",
            file_id=205,
            text="""
            A.TR MOVEMENT CERTIFICATE
            Invoice No: INV-SET1-2024
            Shipment Ref: SET1-SHIP-2024
            Country of dispatch: Turkiye
            Country of destination: Bulgaria
            Goods: PE - HDPE PIPE - HOSTALEN CRP100 BLACK
            Net weight: 23,375 kg
            """,
            confirmed_document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
            page_range=[1],
        ),
        DocumentInput(
            filename="some_helper_custom_doc.pdf",
            file_id=206,
            text="""
            CUSTOMS DECLARATION HELPER
            Invoice No: INV-SET1-2024
            Shipment Ref: SET1-SHIP-2024
            MRN 24BG00580712345678
            Customs Office Sofia
            Broker customs representative
            Description: PE - HDPE PIPE - HOSTALEN CRP100 BLACK HOSTALEN CRP 100 BLACK HDPE poly ethylene
            Commodity Code | 39012090
            Declaration number BG-2024-SET1
            Net weight: 23,375 kg
            """,
            confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
            confirmed_role=DocumentRole.IGNORE,
            page_range=[2],
        ),
    ]


def _bill_of_lading_extraction() -> SchemaExtractionResult:
    """Return fixture schema extraction for the B/L goods row."""

    excerpt = "HOSTALEN CRP 100 BLACK HDPE polyethylene compound HS-No 39012090 935 bags on 17 pallets"
    return SchemaExtractionResult(
        document_type=DocumentType.BILL_OF_LADING,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        line_items=[
            SchemaLineItem(
                description=(
                    "PE - HDPE PIPE - HOSTALEN CRP100 BLACK HOSTALEN CRP 100 BLACK HDPE polyethylene compound"
                ),
                document_hs_code="39012090",
                trade_name="Hostalen CRP 100 Black",
                material_family="polyethylene",
                polymer_type="HDPE",
                product_form="compound",
                package_form="935 bags on 17 pallets",
                primary_form_indicators=["bags", "pallets"],
                source_excerpt=excerpt,
                confidence=0.88,
                source_provenance=[
                    EvidenceProvenance(
                        source_document="Bill_of_Landing.pdf",
                        source_type=DocumentType.BILL_OF_LADING.value,
                        field_path="goods.line_items",
                        excerpt=excerpt,
                        page_number=1,
                        line_number=1,
                        confidence=0.88,
                    )
                ],
            )
        ],
    )


def _inspection_extraction() -> SchemaExtractionResult:
    """Return fixture schema extraction for inspection certificate facts."""

    return SchemaExtractionResult(
        document_type=DocumentType.INSPECTION_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        fields=[
            SchemaFieldValue(
                key="goods.trade_name",
                value="Hostalen CRP 100 Black",
                source_excerpt="Item: HOSTALEN CRP 100 BLACK",
                confidence=0.88,
            ),
            SchemaFieldValue(
                key="goods.material_family",
                value="polyethylene",
                source_excerpt="Material: HDPE / poly ethylene",
                confidence=0.88,
            ),
            SchemaFieldValue(
                key="goods.polymer_type",
                value="HDPE",
                source_excerpt="Material: HDPE / poly ethylene",
                confidence=0.88,
            ),
            SchemaFieldValue(
                key="goods.density",
                value="0.959 g/cm3",
                source_excerpt="Density 0.959 g/cm3",
                confidence=0.88,
            ),
        ],
    )
