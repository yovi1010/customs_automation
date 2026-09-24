# ruff: noqa: RUF001
"""Tests for classify-then-edit document extraction."""

from __future__ import annotations

import json

import pytest

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.extraction_editor import (
    FieldEditAction,
    FieldEditVerdict,
    apply_editor_edits,
    parse_extraction_editor_response,
)
from customs_assistant.batch.document_intelligence.models import (
    ExtractionRunStatus,
    document_legal_function,
)
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet
from tests.test_extraction_evidence_pack import _artifact as _long_layout_artifact


COO_EUR1_OCR = """
EUR.1 Movement Certificate
Certificate No 8821
Exporter Plasmar Ltd
Consignee Importer GmbH
Country of origin Turkey
"""

CONFIRM_OCR = """
Proforma Invoice
Seller Exporter Ltd
Buyer Importer GmbH
Currency EUR
"""


class SequenceEditorProvider:
    """Return scripted editor JSON payloads in call order."""

    def __init__(self, payloads: list[str]) -> None:
        self.payloads = list(payloads)
        self.prompts: list[str] = []

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 2000,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        self.prompts.append(prompt)
        if not self.payloads:
            raise AssertionError("unexpected extra editor call")
        return self.payloads.pop(0)


def _fact(key: str, category: DeclarationFactCategory, value: str, filename: str) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=filename,
                field_path=key,
                excerpt=value,
                page_number=1,
                confidence=0.9,
            )
        ],
    )


def _coo_bundle() -> DocumentBundle:
    filename = "origin.pdf"
    empty = DocumentBundle()
    return DocumentBundle(
        documents=[
            DocumentRecord(
                filename=filename,
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
                confidence=0.8,
                title="Certificate of origin",
            )
        ],
        declaration_facts=empty.declaration_facts.model_copy(
            update={
                "parties": empty.declaration_facts.parties.model_copy(
                    update={
                        "seller": _fact(
                            "party.seller",
                            DeclarationFactCategory.PARTY,
                            "ORIGINAL",
                            filename,
                        )
                    }
                ),
                "countries": empty.declaration_facts.countries.model_copy(
                    update={
                        "origin_country": _fact(
                            "country.origin_country",
                            DeclarationFactCategory.COUNTRY,
                            "Turkey",
                            filename,
                        )
                    }
                ),
            }
        ),
    )


def _editor_payload(
    *,
    document_type: str,
    verdict: str,
    fields: list[dict[str, object]] | None = None,
    other_label: str = "",
    restart_required: bool | None = None,
) -> str:
    if restart_required is None:
        restart_required = verdict in {"replace", "other"}
    return json.dumps(
        {
            "classification": {
                "document_type": document_type,
                "verdict": verdict,
                "other_label": other_label,
                "restart_required": restart_required,
                "confidence": 0.9,
            },
            "fields": fields or [],
            "restart_required": restart_required,
        }
    )


def test_every_document_type_has_schema_and_evidence_policy() -> None:
    """Catalog members resolve to an explicit schema and evidence policy."""

    for document_type in DocumentType:
        schema = get_review_schema(document_type)
        assert schema.document_type == document_type
        assert document_legal_function(document_type)


def test_apply_edits_rejects_stamp_prepaid_and_kgs() -> None:
    """ORIGINAL, PREPAID, and KGS cannot be written even on replace."""

    schema = get_review_schema(DocumentType.PROFORMA_INVOICE)
    markdown = "Proforma Invoice ORIGINAL PREPAID KGS Seller Plasmar Ltd Total 12.00 EUR"
    applied = apply_editor_edits(
        draft={
            "party.seller": "ORIGINAL",
            "invoice.total_amount": "PREPAID",
            "currency.transaction_currency": "KGS",
        },
        edits=[
            FieldEditVerdict(
                key="party.seller",
                verdict=FieldEditAction.REPLACE,
                value="ORIGINAL",
                source_excerpt="ORIGINAL",
            ),
            FieldEditVerdict(
                key="invoice.total_amount",
                verdict=FieldEditAction.REPLACE,
                value="PREPAID",
                source_excerpt="PREPAID",
            ),
            FieldEditVerdict(
                key="currency.transaction_currency",
                verdict=FieldEditAction.REPLACE,
                value="KGS",
                source_excerpt="KGS",
            ),
        ],
        schema=schema,
        markdown=markdown,
    )
    actions = {item.key: item.action for item in applied}
    assert actions["party.seller"] == "clear"
    assert actions["invoice.total_amount"] == "clear"
    assert actions["currency.transaction_currency"] == "clear"


def test_malformed_fields_json_still_returns_classification() -> None:
    """Packing-list shape errors must not drop a valid classification."""

    raw = json.dumps(
        {
            "classification": {
                "document_type": "packing_list",
                "verdict": "confirm",
                "restart_required": False,
                "confidence": 0.8,
            },
            "fields": {"not": "a list"},
            "restart_required": False,
        }
    )

    response, paths = parse_extraction_editor_response(raw)

    assert response is not None
    assert response.classification.document_type is DocumentType.PACKING_LIST
    assert response.fields == []
    assert paths == ()


@pytest.mark.asyncio
async def test_confirm_keeps_seller_and_fills_empty_buyer() -> None:
    """A confirmed type edits missing fields from markdown spans only."""

    filename = "proforma.pdf"
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename=filename,
                document_type=DocumentType.PROFORMA_INVOICE,
                role=DocumentRole.SUPPORTING_VALUATION,
                confidence=0.8,
            )
        ]
    )
    bundle.declaration_facts.parties.seller = _fact(
        "party.seller",
        DeclarationFactCategory.PARTY,
        "Exporter Ltd",
        filename,
    )
    provider = SequenceEditorProvider(
        [
            _editor_payload(
                document_type="proforma_invoice",
                verdict="confirm",
                fields=[
                    {
                        "key": "party.seller",
                        "verdict": "confirm",
                        "value": None,
                        "source_excerpt": "Seller Exporter Ltd",
                        "confidence": 0.9,
                    },
                    {
                        "key": "party.buyer",
                        "verdict": "replace",
                        "value": "Importer GmbH",
                        "source_excerpt": "Buyer Importer GmbH",
                        "confidence": 0.9,
                    },
                ],
            )
        ]
    )

    enriched = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=CONFIRM_OCR,
        base_bundle=bundle,
        filename=filename,
    )

    assert provider.payloads == []
    assert enriched.declaration_facts.parties.seller is not None
    assert enriched.declaration_facts.parties.seller.value == "Exporter Ltd"
    assert enriched.declaration_facts.parties.buyer is not None
    assert enriched.declaration_facts.parties.buyer.value == "Importer GmbH"


@pytest.mark.asyncio
async def test_wrong_type_restarts_on_eur1_schema() -> None:
    """A CoO draft with EUR.1 markdown must restart once and drop CoO writes."""

    filename = "origin.pdf"
    bundle = _coo_bundle()
    provider = SequenceEditorProvider(
        [
            _editor_payload(
                document_type="eur1_movement_certificate",
                verdict="replace",
                fields=[
                    {
                        "key": "party.seller",
                        "verdict": "replace",
                        "value": "SHOULD_NOT_APPLY",
                        "source_excerpt": "SHOULD_NOT_APPLY",
                    }
                ],
            ),
            _editor_payload(
                document_type="eur1_movement_certificate",
                verdict="confirm",
                fields=[
                    {
                        "key": "origin.proof_type",
                        "verdict": "replace",
                        "value": "EUR.1",
                        "source_excerpt": "EUR.1 Movement Certificate",
                    }
                ],
            ),
        ]
    )

    enriched = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=COO_EUR1_OCR,
        base_bundle=bundle,
        filename=filename,
    )

    assert len(provider.prompts) == 2
    assert "Type locked: true" in provider.prompts[1]
    assert enriched.documents[0].document_type is DocumentType.EUR1_MOVEMENT_CERTIFICATE
    assert "SHOULD_NOT_APPLY" not in json.dumps(enriched.model_dump(mode="json"))
    stages = [
        event.stage.value
        for trace in enriched.extraction_run_traces
        for event in trace.events
    ]
    assert "classification_restart" in stages


@pytest.mark.asyncio
async def test_type_restart_keeps_all_layout_chunks_and_recovery_image() -> None:
    """A schema restart must extract tail evidence from the same full source."""
    class ImageEditorProvider(SequenceEditorProvider):
        def __init__(self, payloads: list[str]) -> None:
            super().__init__(payloads)
            self.images: list[str] = []

        async def generate_with_image(self, prompt: str, image_base64: str, **kwargs: object) -> str:
            self.images.append(image_base64)
            return await self.generate(prompt, **kwargs)

    provider = ImageEditorProvider([
        _editor_payload(document_type="eur1_movement_certificate", verdict="replace"),
        *[_editor_payload(document_type="eur1_movement_certificate", verdict="confirm")
          for _ in range(30)],
    ])
    agent = DocumentObjectExtractionAgent(
        llm_provider=provider, enabled=True, repair_enabled=False, verify_material_fields=False,
    )
    agent.max_chars = 4_000
    layout = _long_layout_artifact(long=True)
    enriched = await agent.enrich_bundle(
        ocr_text=layout.normalized_text, base_bundle=_coo_bundle(), filename="origin.pdf",
        layout_artifact=layout, source_image_base64="synthetic-image", source_image_page_number=2,
    )

    restarted = [prompt for prompt in provider.prompts
                 if "Current schema type: eur1_movement_certificate" in prompt]
    assert enriched.documents[0].document_type is DocumentType.EUR1_MOVEMENT_CERTIFICATE
    assert "AFTER OLD CUTOFF" in "\n".join(restarted)
    assert len(restarted) > 1
    assert provider.images == ["synthetic-image", "synthetic-image"]
    assert enriched.extraction_run_traces[0].truncated is False


@pytest.mark.asyncio
async def test_unknown_stops_without_second_reconcile() -> None:
    """Unknown classification stops the loop without a type-locked pass."""

    filename = "origin.pdf"
    bundle = _coo_bundle()
    provider = SequenceEditorProvider(
        [_editor_payload(document_type="unknown", verdict="unknown")]
    )

    enriched = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=COO_EUR1_OCR,
        base_bundle=bundle,
        filename=filename,
    )

    assert provider.payloads == []
    assert len(provider.prompts) == 1
    assert enriched.documents[0].document_type is DocumentType.CERTIFICATE_OF_ORIGIN
    assert enriched.extraction_run_traces[-1].terminal_status.value == "blocked"


@pytest.mark.asyncio
async def test_other_restarts_on_generic_schema() -> None:
    """Other plus other_label restarts onto the generic/other schema."""

    filename = "origin.pdf"
    bundle = _coo_bundle()
    provider = SequenceEditorProvider(
        [
            _editor_payload(
                document_type="other",
                verdict="other",
                other_label="Warehouse receipt",
            ),
            _editor_payload(
                document_type="other",
                verdict="confirm",
                fields=[
                    {
                        "key": "invoice.invoice_number",
                        "verdict": "replace",
                        "value": "8821",
                        "source_excerpt": "Certificate No 8821",
                    }
                ],
            ),
        ]
    )

    enriched = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=COO_EUR1_OCR,
        base_bundle=bundle,
        filename=filename,
    )

    assert len(provider.prompts) == 2
    assert enriched.documents[0].document_type is DocumentType.OTHER
    assert enriched.documents[0].other_label == "Warehouse receipt"


def test_comparison_excludes_alternatives_and_service_invoice_currency() -> None:
    """Rejected alternatives and service-invoice BGN must not compete on diffs."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.alternatives.append(
        _fact(
            "currency.transaction_currency",
            DeclarationFactCategory.CURRENCY,
            "KGS",
            "synthetic_packing_list.pdf",
        )
    )
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_service_invoice.pdf",
            document_type=DocumentType.SERVICE_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
            facts=[
                EvidenceFact(
                    key="currency.transaction_currency",
                    value="BGN",
                    provenance=[
                        EvidenceProvenance(
                            source_document="synthetic_service_invoice.pdf",
                            field_path="currency.transaction_currency",
                            excerpt="Amount 70.00 BGN",
                        )
                    ],
                )
            ],
        )
    )

    matrix = build_packet_comparison_matrix(bundle)
    currency = next(
        field for field in matrix.fields if field.field_key == "currency.transaction_currency"
    )

    assert currency.status == ComparisonFieldStatus.MATCH
    assert all("KGS" not in (option.value_text or "") for option in currency.options)
    assert all("BGN" not in source.value_text for source in currency.sources)
    assert currency.options == []


def test_apply_edits_clears_money_only_goods_description() -> None:
    """A money string is not a goods description even on confirm."""

    schema = get_review_schema(DocumentType.PACKING_LIST)
    markdown = "Commercial Invoice Total 25.712,50 EUR HDPE granules"
    applied = apply_editor_edits(
        draft={"goods.description": "25.712,50 EUR"},
        edits=[
            FieldEditVerdict(
                key="goods.description",
                verdict=FieldEditAction.CONFIRM,
                value=None,
                source_excerpt="25.712,50 EUR",
                confidence=0.9,
            )
        ],
        schema=schema,
        markdown=markdown,
    )

    actions = {item.key: item.action for item in applied if item.key == "goods.description"}
    assert actions["goods.description"] == "clear"


def test_party_placeholder_adress_and_form_box_tails_are_rejected() -> None:
    """CMR caption typos and numbered invoice boxes are not party values."""

    from customs_assistant.batch.document_intelligence.reconciler.extractors.declaration_facts.party import (
        PartyFactExtractorMixin,
        party_value_is_placeholder,
    )

    assert party_value_is_placeholder("(name, adress, country)")
    assert party_value_is_placeholder("name")
    assert party_value_is_placeholder("adress")
    assert not party_value_is_placeholder("Balkan Polymers AD")

    class _Harness(PartyFactExtractorMixin):
        pass

    trimmed, stopped = _Harness()._trim_party_line_at_embedded_stop(
        "Balkan Polymers AD 8) No &"
    )
    assert trimmed == "Balkan Polymers AD"
    assert stopped is True
    lc_trimmed, lc_stopped = _Harness()._trim_party_line_at_embedded_stop(
        "Balkan Polymers AD 9) L/C No &"
    )
    assert lc_trimmed == "Balkan Polymers AD"
    assert lc_stopped is True


@pytest.mark.asyncio
async def test_service_invoice_restart_to_commercial_primary_is_ignored() -> None:
    """A service invoice cannot restart into commercial invoice + primary."""

    filename = "custom_import_inv.pdf"
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename=filename,
                document_type=DocumentType.SERVICE_INVOICE,
                role=DocumentRole.SUPPORTING_VALUATION,
                confidence=0.8,
            )
        ],
        primary_goods_document="commercial_invoice.pdf",
    )
    provider = SequenceEditorProvider(
        [_editor_payload(document_type="commercial_invoice", verdict="replace")]
    )

    enriched = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text="Service Invoice Customs brokerage Total 70.00 BGN",
        base_bundle=bundle,
        filename=filename,
        user_primary_filename="commercial_invoice.pdf",
    )

    assert provider.payloads == []
    assert len(provider.prompts) == 1
    assert enriched.documents[0].document_type is DocumentType.SERVICE_INVOICE
    assert enriched.documents[0].role is DocumentRole.SUPPORTING_VALUATION


def test_pin_user_primary_keeps_one_primary_file() -> None:
    """Exactly one upload file may keep the primary goods-invoice role."""

    from customs_assistant.batch.document_intelligence.primary_pinning import (
        pin_user_primary_records,
    )

    records = [
        DocumentRecord(
            filename="commercial_invoice.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            filename="custom_import_inv.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            filename="cmr.pdf",
            document_type=DocumentType.CMR,
            role=DocumentRole.SUPPORTING_TRANSPORT,
        ),
    ]

    pinned = pin_user_primary_records(records, "commercial_invoice.pdf")

    assert pinned is records[0]
    assert records[0].role is DocumentRole.PRIMARY_GOODS_INVOICE
    assert records[1].role is DocumentRole.SUPPORTING_VALUATION
    assert records[1].document_type is DocumentType.COMMERCIAL_INVOICE
    assert records[2].role is DocumentRole.SUPPORTING_TRANSPORT


def test_commercial_invoice_restart_requires_user_primary_file() -> None:
    """A known primary upload prevents another document from becoming main invoice."""

    from customs_assistant.batch.document_intelligence.primary_pinning import (
        commercial_invoice_restart_allowed,
    )

    assert (
        commercial_invoice_restart_allowed(
            DocumentType.OTHER,
            DocumentType.COMMERCIAL_INVOICE,
            filename="commercial_invoice.pdf",
            user_primary_filename="commercial_invoice.pdf",
        )
        is True
    )
    assert (
        commercial_invoice_restart_allowed(
            DocumentType.OTHER,
            DocumentType.COMMERCIAL_INVOICE,
            filename="declaration_temp_storage.pdf",
            user_primary_filename="commercial_invoice.pdf",
        )
        is False
    )


def test_pin_user_primary_keeps_supporting_segments_of_the_same_upload() -> None:
    """Page segments of the marked primary PDF are not all goods invoices."""

    from customs_assistant.batch.document_intelligence.primary_pinning import (
        pin_user_primary_records,
    )

    records = [
        DocumentRecord(
            filename="packet.pdf#pages=1",
            parent_filename="packet.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            filename="packet.pdf#pages=2",
            parent_filename="packet.pdf",
            document_type=DocumentType.FREIGHT_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
        ),
        DocumentRecord(
            filename="packet.pdf#pages=3",
            parent_filename="packet.pdf",
            document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            role=DocumentRole.SUPPORTING_ORIGIN,
        ),
    ]

    pinned = pin_user_primary_records(records, "packet.pdf")

    assert pinned is records[0]
    assert records[0].role is DocumentRole.PRIMARY_GOODS_INVOICE
    assert records[1].role is DocumentRole.SUPPORTING_VALUATION
    assert records[2].role is DocumentRole.SUPPORTING_ORIGIN


def test_pin_user_primary_demotes_same_upload_segments_stamped_primary() -> None:
    """A bundled PDF must not promote freight or A.TR pages to goods invoice."""

    from customs_assistant.batch.document_intelligence.primary_pinning import (
        pin_user_primary_records,
    )

    records = [
        DocumentRecord(
            filename="packet.pdf#pages=1",
            parent_filename="packet.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            filename="packet.pdf#pages=2",
            parent_filename="packet.pdf",
            document_type=DocumentType.FREIGHT_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            filename="packet.pdf#pages=3",
            parent_filename="packet.pdf",
            document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentRecord(
            filename="packet.pdf#pages=4",
            parent_filename="packet.pdf",
            document_type=DocumentType.CREDIT_NOTE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
    ]

    pinned = pin_user_primary_records(records, "packet.pdf")

    assert pinned is records[0]
    assert records[0].role is DocumentRole.PRIMARY_GOODS_INVOICE
    assert records[1].role is not DocumentRole.PRIMARY_GOODS_INVOICE
    assert records[2].role is DocumentRole.SUPPORTING_ORIGIN
    assert records[3].role is DocumentRole.SUPPORTING_VALUATION


@pytest.mark.asyncio
async def test_editor_layout_processes_all_ordered_chunks_without_truncation() -> None:
    """Oversized evidence is extracted chunk by chunk with complete coverage."""

    filename = "packing.pdf"
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename=filename,
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
                confidence=0.8,
            )
        ]
    )
    provider = SequenceEditorProvider(
        [
            *[_editor_payload(
                document_type="packing_list",
                verdict="confirm",
                fields=[],
            ) for _ in range(10)]
        ]
    )
    agent = DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )
    agent.max_chars = 4_000
    layout = _long_layout_artifact(long=True)
    enriched = await agent.enrich_bundle(
        ocr_text=layout.normalized_text,
        base_bundle=bundle,
        filename=filename,
        layout_artifact=layout,
        document_type_override=DocumentType.PACKING_LIST,
    )

    assert provider.prompts
    assert "AFTER OLD CUTOFF" in "\n".join(provider.prompts)
    assert len(provider.prompts) > 1
    trace = enriched.extraction_run_traces[0]
    assert trace.truncated is False


@pytest.mark.asyncio
@pytest.mark.parametrize("country_value", ["China", "CN"])
async def test_short_certificate_keeps_complete_text_when_layout_metadata_overflows(country_value: str) -> None:
    """Evidence metadata must not crowd out a short certificate's country field."""
    from customs_assistant.batch.ocr_quality import OcrLayoutBlock
    lines = ["Certificate of origin", "Exporter Synthetic Export Ltd"]
    lines.extend(f"Administrative field {index}" for index in range(25))
    lines.extend(["Country of origin", "China"])
    text = "\n".join(lines)
    bundle = _coo_bundle()
    bundle.declaration_facts.countries.origin_country = None
    payload = _editor_payload(
        document_type="certificate_of_origin", verdict="confirm", fields=[{
            "key": "country.origin_country", "verdict": "replace",
            "value": country_value, "source_excerpt": "China", "confidence": 0.9,
        }],
    )
    provider = SequenceEditorProvider([payload] * 5)
    agent = DocumentObjectExtractionAgent(llm_provider=provider, enabled=True,
                                         repair_enabled=False, verify_material_fields=False)
    agent.max_chars = 4000
    template = _long_layout_artifact()
    page = template.pages[0].model_copy(update={
        "tables": [], "blocks": [OcrLayoutBlock(block_id=f"block-{i}", text=line)
                                    for i, line in enumerate(lines)],
    })
    layout = template.model_copy(update={"normalized_text": text, "pages": [page]})
    enriched = await agent.enrich_bundle(
        ocr_text=text, base_bundle=bundle, filename="origin.pdf", layout_artifact=layout,
        document_type_override=DocumentType.CERTIFICATE_OF_ORIGIN,
    )
    assert all(line in "\n".join(provider.prompts) for line in lines)
    assert enriched.declaration_facts.countries.origin_country.value == "China"
    field = next(field for field in build_packet_comparison_matrix(enriched).fields
                 if field.field_key == "country.origin_country")
    assert field.status is ComparisonFieldStatus.MATCH
    enriched.declaration_facts.countries.origin_country = None
    enriched.origin_evidence.claimed_origin = None
    missing = next(field for field in build_packet_comparison_matrix(enriched).fields
                   if field.field_key == "country.origin_country")
    assert missing.review_reason != "origin_evidence_truncated"
