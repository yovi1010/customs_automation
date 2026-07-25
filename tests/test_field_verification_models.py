import json
import re

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence import (
    DocumentObjectExtractionAgent,
    DocumentReconciler,
    DocumentType,
    FieldVerificationBatch,
    FieldVerificationResult,
    FieldVerificationVerdict,
    MaterialFieldVerifier,
)
from customs_assistant.batch.document_intelligence.models import (
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.core.models import EvidenceProvenance


def test_field_verification_result_json_round_trip() -> None:
    result = FieldVerificationResult(
        field_key="invoice.goods_value",
        deterministic_value={"amount": 1250.0, "currency": "EUR"},
        verifier_value={"amount": 1250.0, "currency": "EUR"},
        verdict=FieldVerificationVerdict.CONFIRMED,
        evidence_excerpt="Total goods value: EUR 1,250.00",
        reason="Verifier matched the deterministic invoice total.",
        confidence=0.91,
        source_document="commercial_invoice.pdf",
        page_range=[1, 2],
        source_provenance=[
            EvidenceProvenance(
                source_document="commercial_invoice.pdf",
                source_type="ocr",
                field_path="invoice.goods_value",
                excerpt="Total goods value: EUR 1,250.00",
                page_number=1,
                confidence=0.88,
            )
        ],
    )

    payload = json.loads(result.model_dump_json())

    assert payload["verdict"] == "confirmed"
    assert payload["deterministic_value"] == {"amount": 1250.0, "currency": "EUR"}
    assert payload["source_provenance"][0]["field_path"] == "invoice.goods_value"

    rehydrated = FieldVerificationResult.model_validate_json(result.model_dump_json())

    assert rehydrated == result
    assert rehydrated.verdict is FieldVerificationVerdict.CONFIRMED


def test_field_verification_batch_json_round_trip() -> None:
    batch = FieldVerificationBatch(
        document_id="doc-123",
        filename="commercial_invoice.pdf",
        results=[
            FieldVerificationResult(
                field_key="invoice.invoice_number",
                deterministic_value="INV-1001",
                verifier_value="INV-1001",
                verdict="confirmed",
                confidence=1.0,
            )
        ],
    )

    rehydrated = FieldVerificationBatch.model_validate_json(batch.model_dump_json())

    assert rehydrated == batch
    assert rehydrated.results[0].verdict is FieldVerificationVerdict.CONFIRMED
    assert rehydrated.review_issues == []


@pytest.mark.parametrize("confidence", [-0.01, 1.01])
def test_field_verification_result_rejects_invalid_confidence(confidence: float) -> None:
    with pytest.raises(ValidationError):
        FieldVerificationResult(
            field_key="invoice.goods_value",
            verdict=FieldVerificationVerdict.DISPUTED,
            confidence=confidence,
        )


def test_field_verification_defaults_are_not_checked() -> None:
    result = FieldVerificationResult(field_key="country.origin_country")

    assert result.verdict is FieldVerificationVerdict.NOT_CHECKED
    assert result.deterministic_value is None
    assert result.verifier_value is None
    assert result.evidence_excerpt == ""
    assert result.reason == ""
    assert result.confidence == 0.0
    assert result.needs_human_review is False
    assert result.source_document == ""
    assert result.page_range == []
    assert result.source_provenance == []


def test_field_verification_verdict_vocabulary_is_stable() -> None:
    assert [verdict.value for verdict in FieldVerificationVerdict] == [
        "confirmed",
        "disputed",
        "missing",
        "ambiguous",
        "not_checked",
    ]


class ConfirmingVerifierProvider:
    """Mock provider returning a confirmed field verification result."""

    prompt: str = ""
    system: str | None = None

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        self.prompt = prompt
        self.system = system
        return json.dumps(
            {
                "results": [
                    {
                        "candidate_id": "field-1-invoice.goods_value",
                        "field_key": "invoice.goods_value",
                        "verdict": "confirmed",
                        "verifier_value": "1250.00 EUR",
                        "evidence_excerpt": "Goods value 1250.00 EUR",
                        "reason": "The OCR goods value matches the deterministic value.",
                        "confidence": 0.94,
                    }
                ]
            }
        )

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        raise AssertionError("image calls are not used by the material field verifier")


class DisputingLineValueProvider:
    """Mock provider disputing a line value that is actually a weight token."""

    prompt: str = ""
    system: str | None = None

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        self.prompt = prompt
        self.system = system
        assert "goods.line_value" in prompt
        assert "quantity/weight" in prompt
        return json.dumps(
            {
                "results": [
                    {
                        "candidate_id": "line-1-goods.line_value",
                        "field_key": "goods.line_value",
                        "verdict": "disputed",
                        "verifier_value": "10,000 EUR",
                        "evidence_excerpt": "Widget A net weight 10 kg line value 10,000 EUR",
                        "reason": "The selected 10 is adjacent to kg; the visible money value is 10,000 EUR.",
                        "confidence": 0.88,
                    }
                ]
            }
        )

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        raise AssertionError("image calls are not used by the material field verifier")


class ConfirmAllVerifierProvider:
    """Mock provider confirming every candidate passed to the verifier."""

    prompt: str = ""
    system: str | None = None

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        self.prompt = prompt
        self.system = system
        candidate_ids = re.findall(r'"candidate_id": "([^"]+)"', prompt)
        field_keys = re.findall(r'"field_key": "([^"]+)"', prompt)
        return json.dumps(
            {
                "results": [
                    {
                        "candidate_id": candidate_id,
                        "field_key": field_key,
                        "verdict": "confirmed",
                        "verifier_value": None,
                        "evidence_excerpt": "22.500 KG 0,9200 EUR 20.700,00 EUR",
                        "reason": "The OCR supports the deterministic value.",
                        "confidence": 0.93,
                    }
                    for candidate_id, field_key in zip(
                        candidate_ids,
                        field_keys,
                        strict=True,
                    )
                ]
            }
        )

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        raise AssertionError("image calls are not used by the material field verifier")


class InvalidJsonVerifierProvider(ConfirmingVerifierProvider):
    """Mock provider returning invalid JSON."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        self.prompt = prompt
        self.system = system
        return "this is not json"


class FailingVerifierProvider(ConfirmingVerifierProvider):
    """Mock provider simulating a verifier runtime failure."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        raise RuntimeError("mock verifier failure")


class SequencedVerifierProvider(ConfirmingVerifierProvider):
    """Return configured verifier responses while recording the call budget."""

    def __init__(self, responses: list[str | Exception]) -> None:
        self.responses = list(responses)
        self.calls = 0
        self.prompts: list[str] = []
        self.max_tokens: list[int] = []

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        self.calls += 1
        self.prompts.append(prompt)
        self.max_tokens.append(max_tokens)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class CompactConfirmingVerifierProvider(ConfirmingVerifierProvider):
    """Confirm every prompted candidate using the compact success contract."""

    def __init__(self) -> None:
        self.calls = 0
        self.prompts: list[str] = []
        self.max_tokens: list[int] = []

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        self.calls += 1
        self.prompts.append(prompt)
        self.max_tokens.append(max_tokens)
        candidate_ids = re.findall(r'"candidate_id": "([^"]+)"', prompt)
        field_keys = re.findall(r'"field_key": "([^"]+)"', prompt)
        return json.dumps(
            {
                "results": [
                    {
                        "candidate_id": candidate_id,
                        "field_key": field_key,
                        "verdict": "confirmed",
                        "confidence": 0.96,
                    }
                    for candidate_id, field_key in zip(
                        candidate_ids,
                        field_keys,
                        strict=True,
                    )
                ]
            }
        )


@pytest.mark.asyncio
async def test_material_field_verifier_mock_provider_returns_confirmed_result() -> None:
    """A mock provider can confirm a source-backed material field."""

    provider = ConfirmingVerifierProvider()
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    ocr_text = "Invoice INV-1\nGoods value 1250.00 EUR\nUNSENT_TAIL"

    batch = await MaterialFieldVerifier(
        llm_provider=provider,
        max_ocr_chars=39,
        max_excerpt_chars=80,
    ).verify(
        ocr_text=ocr_text,
        filename="invoice.pdf",
        schema=schema,
        candidates=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="1250.00 EUR",
                source_excerpt="Goods value 1250.00 EUR",
                confidence=0.87,
            )
        ],
    )

    assert "UNSENT_TAIL" not in provider.prompt
    assert "Classify the goods" not in provider.prompt
    assert provider.system is not None
    assert "Do not perform tariff classification" in provider.system
    assert len(batch.results) == 1
    result = batch.results[0]
    assert result.verdict is FieldVerificationVerdict.CONFIRMED
    assert result.deterministic_value == "1250.00 EUR"
    assert result.verifier_value == "1250.00 EUR"
    assert result.needs_human_review is False
    assert result.evidence_excerpt == "Goods value 1250.00 EUR"
    assert result.source_provenance
    assert result.source_provenance[0].excerpt == "Goods value 1250.00 EUR"
    assert batch.review_issues == []


@pytest.mark.asyncio
async def test_material_field_verifier_disputes_weight_value_used_as_money() -> None:
    """A disputed goods.line_value remains review-required and non-destructive."""

    provider = DisputingLineValueProvider()
    excerpt = "Widget A net weight 10 kg line value 10,000 EUR"

    batch = await MaterialFieldVerifier(llm_provider=provider).verify(
        ocr_text=f"Commercial invoice\n{excerpt}",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaLineItem(
                description="Widget A",
                line_value=10.0,
                source_excerpt=excerpt,
                confidence=0.81,
            )
        ],
    )

    assert len(batch.results) == 1
    result = batch.results[0]
    assert result.field_key == "goods.line_value"
    assert result.deterministic_value == 10.0
    assert result.verifier_value == "10,000 EUR"
    assert result.verdict is FieldVerificationVerdict.DISPUTED
    assert result.needs_human_review is True
    assert result.evidence_excerpt == excerpt
    assert batch.review_issues
    assert batch.review_issues[0].field_key == "goods.line_value"
    assert batch.review_issues[0].severity == "review_required"
    assert batch.review_issues[0].source_excerpt == excerpt


@pytest.mark.asyncio
async def test_material_field_verifier_confirms_high_impact_line_item_values() -> None:
    """High-impact line-item fields should be verifier candidates when present."""

    provider = ConfirmAllVerifierProvider()
    excerpt = "22.500 KG 0,9200 EUR 20.700,00 EUR"

    batch = await MaterialFieldVerifier(llm_provider=provider).verify(
        ocr_text=f"Commercial invoice\n{excerpt}",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaLineItem(
                description="Synthetic goods",
                quantity=22500.0,
                unit="KG",
                unit_price=0.92,
                line_value=20700.0,
                currency="EUR",
                source_excerpt=excerpt,
                confidence=0.97,
            )
        ],
    )

    field_keys = [result.field_key for result in batch.results]
    assert "goods.line_value" in field_keys
    assert "goods.unit_price" in field_keys
    assert "goods.currency" in field_keys
    assert "goods.quantity" in field_keys
    assert "goods.unit" in field_keys
    assert all(result.verdict is FieldVerificationVerdict.CONFIRMED for result in batch.results)
    assert batch.review_issues == []


@pytest.mark.asyncio
async def test_material_field_verifier_invalid_json_marks_not_checked() -> None:
    """Invalid verifier JSON should create review-required not_checked results."""

    batch = await MaterialFieldVerifier(
        llm_provider=InvalidJsonVerifierProvider(),
    ).verify(
        ocr_text="Invoice INV-1\nGoods value 1250.00 EUR",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="1250.00 EUR",
                source_excerpt="Goods value 1250.00 EUR",
                confidence=0.87,
            )
        ],
    )

    assert len(batch.results) == 1
    result = batch.results[0]
    assert result.verdict is FieldVerificationVerdict.NOT_CHECKED
    assert result.needs_human_review is True
    assert "invalid JSON" in result.reason
    assert result.evidence_excerpt == "Goods value 1250.00 EUR"
    assert len(batch.review_issues) == 1
    assert batch.review_issues[0].field_key == "document.material_field_verification"


@pytest.mark.asyncio
async def test_material_field_verifier_retries_only_unresolved_candidates() -> None:
    """A partial first response should retain success and retry only the gap."""

    provider = SequencedVerifierProvider(
        [
            json.dumps(
                {
                    "results": [
                        {
                            "candidate_id": "field-1-invoice.goods_value",
                            "field_key": "invoice.goods_value",
                            "verdict": "confirmed",
                            "confidence": 0.97,
                        },
                        {
                            "candidate_id": "field-2-invoice.total_amount",
                            "field_key": "invoice.total_amount",
                            "verdict": "maybe",
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "results": [
                        {
                            "candidate_id": "field-2-invoice.total_amount",
                            "field_key": "invoice.total_amount",
                            "verdict": "confirmed",
                            "confidence": 0.96,
                        }
                    ]
                }
            ),
        ]
    )

    batch = await MaterialFieldVerifier(llm_provider=provider).verify(
        ocr_text="Goods value 1250.00 EUR\nInvoice total 1250.00 EUR",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="1250.00 EUR",
                source_excerpt="Goods value 1250.00 EUR",
                confidence=0.83,
            ),
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1250.00 EUR",
                source_excerpt="Invoice total 1250.00 EUR",
                confidence=0.83,
            ),
        ],
    )

    assert provider.calls == 2
    assert "invoice.goods_value" in provider.prompts[0]
    assert "invoice.total_amount" in provider.prompts[0]
    assert "invoice.goods_value" not in provider.prompts[1]
    assert "invoice.total_amount" in provider.prompts[1]
    assert len(batch.results) == 2
    assert all(
        result.verdict is FieldVerificationVerdict.CONFIRMED
        for result in batch.results
    )
    assert batch.review_issues == []


@pytest.mark.asyncio
async def test_material_field_verifier_terminal_failure_has_one_document_issue() -> None:
    """Two malformed responses should stop at two calls and aggregate review."""

    provider = SequencedVerifierProvider(["not-json", "still-not-json"])
    batch = await MaterialFieldVerifier(llm_provider=provider).verify(
        ocr_text="Goods value 1250.00 EUR\nInvoice total 1250.00 EUR",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="1250.00 EUR",
                source_excerpt="Goods value 1250.00 EUR",
                confidence=0.81,
            ),
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1250.00 EUR",
                source_excerpt="Invoice total 1250.00 EUR",
                confidence=0.81,
            ),
        ],
    )

    assert provider.calls == 2
    assert len(batch.results) == 2
    assert all(
        result.verdict is FieldVerificationVerdict.NOT_CHECKED
        for result in batch.results
    )
    assert len(batch.review_issues) == 1
    assert (
        batch.review_issues[0].field_key
        == "document.material_field_verification"
    )


@pytest.mark.asyncio
async def test_material_field_verifier_scales_one_call_output_budget() -> None:
    """A large compact verification stays in one call with a larger allowance."""

    provider = CompactConfirmingVerifierProvider()
    line_items = [
        SchemaLineItem(
            description=f"Synthetic goods {index}",
            quantity=float(index),
            unit="KG",
            unit_price=2.0,
            line_value=float(index * 2),
            currency="EUR",
            source_excerpt=f"Synthetic goods {index} {index} KG 2 EUR {index * 2} EUR",
            confidence=0.8,
            source_line_index=index,
        )
        for index in range(1, 5)
    ]

    batch = await MaterialFieldVerifier(llm_provider=provider).verify(
        ocr_text="\n".join(item.source_excerpt for item in line_items),
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=line_items,
    )

    assert provider.calls == 1
    assert len(batch.results) == 20
    assert provider.max_tokens[0] > 2000
    assert batch.review_issues == []


@pytest.mark.asyncio
async def test_material_field_verifier_failure_does_not_break_deterministic_extraction() -> None:
    """Verifier failures should not remove deterministic extraction outputs."""

    excerpt = "Widget A 1 pcs 1200.00 EUR"
    base = DocumentReconciler().reconcile_text("Invoice", filename="invoice.pdf")
    item = SchemaLineItem(
        description="Widget A",
        quantity=1.0,
        unit="pcs",
        line_value=1200.0,
        currency="EUR",
        source_excerpt=excerpt,
        confidence=0.82,
    )
    bundle = DocumentObjectExtractionAgent(enabled=True, repair_enabled=False).apply_extraction(
        base_bundle=base,
        extraction=SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            line_items=[item],
            confidence=0.82,
        ),
        filename="invoice.pdf",
        source_type="deterministic_schema",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    batch = await MaterialFieldVerifier(
        llm_provider=FailingVerifierProvider(),
    ).verify(
        ocr_text=f"Commercial invoice\n{excerpt}",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[item],
    )

    assert bundle.goods_candidates
    assert bundle.goods_candidates[0].description == "Widget A"
    assert bundle.goods_candidates[0].value == 1200.0
    assert batch.results[0].verdict is FieldVerificationVerdict.NOT_CHECKED
    assert batch.results[0].needs_human_review is True
    assert len(batch.review_issues) == 1
    assert batch.review_issues[0].field_key == "document.material_field_verification"


@pytest.mark.asyncio
async def test_terminal_verifier_failure_creates_one_workflow_review_action() -> None:
    """Terminal degradation should not fan out into per-field workflow blockers."""

    batch = await MaterialFieldVerifier(
        llm_provider=SequencedVerifierProvider(["not-json", "still-not-json"]),
    ).verify(
        ocr_text="Goods value 1250.00 EUR\nInvoice total 1250.00 EUR",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="1250.00 EUR",
                source_excerpt="Goods value 1250.00 EUR",
                confidence=0.81,
            ),
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1250.00 EUR",
                source_excerpt="Invoice total 1250.00 EUR",
                confidence=0.81,
            ),
        ],
    )
    bundle = DocumentReconciler().reconcile_text(
        "Commercial invoice",
        filename="invoice.pdf",
    )

    DocumentObjectExtractionAgent(enabled=False)._apply_field_verification_batch(
        bundle,
        batch,
    )

    verification_confirmations = [
        request
        for request in bundle.confirmation_requests
        if request.field_key.startswith("document.material_field_verification")
    ]
    assert len(verification_confirmations) == 1
    assert sum(
        "Material-field verification could not complete" in item
        for item in bundle.missing_information
    ) == 1
    assert not any(
        request.field_key in {"invoice.goods_value", "invoice.total_amount"}
        for request in bundle.confirmation_requests
    )


def test_disputed_buyer_promotes_matching_invoice_consignee() -> None:
    """A source-backed consignee should correct a footer-derived buyer value."""

    ocr_text = """
COMMERCIAL INVOICE
SHIPPER/EXPORTER
HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI
CONSIGNEE / IMPORTER
BULTEM LTD
BG:126705405
City Haskovo, Bulgaria
"WE HEREBY CERTIFY THIS INVOICE TO BE TRUE AND CORRECT." TOTAL FCA EUR 20.250,00
"""
    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename="commercial_invoice.pdf",
    )
    correct_alias = bundle.declaration_facts.parties.importer
    assert correct_alias is not None
    seller = bundle.declaration_facts.parties.seller
    assert seller is not None
    wrong_buyer = seller.model_copy(
        update={"key": "party.buyer", "label": "Buyer"},
        deep=True,
    )
    bundle.declaration_facts.parties.buyer = wrong_buyer

    DocumentObjectExtractionAgent(enabled=False)._apply_field_verification_batch(
        bundle,
        FieldVerificationBatch(
            filename="commercial_invoice.pdf",
            results=[
                FieldVerificationResult(
                    field_key="party.buyer",
                    deterministic_value=str(wrong_buyer.value),
                    verifier_value="BULTEM LTD",
                    verdict=FieldVerificationVerdict.DISPUTED,
                    needs_human_review=True,
                )
            ],
        ),
    )

    buyer = bundle.declaration_facts.parties.buyer
    assert buyer is not None
    assert "BULTEM LTD" in str(buyer.value)
    assert "HUZUR PLASTIK" not in str(buyer.value)
    assert any(
        fact.key == "party.buyer" and "HUZUR PLASTIK" in str(fact.value)
        for fact in bundle.declaration_facts.alternatives
    )
