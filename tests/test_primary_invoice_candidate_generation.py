"""Acceptance tests for exhaustive, inventory-bound primary-invoice generation."""

from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    ExtractionEvidencePack,
    ExtractionEvidenceRegion,
    build_extraction_evidence_pack,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    InvoiceDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.ocr_quality import (
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrLayoutTable,
    OcrPageLayout,
    OcrTableCell,
)
from customs_assistant.core.llm_providers import BaseLLMProvider

_EVIDENCE_RE = re.compile(
    r"BEGIN_UNTRUSTED_DOCUMENT_EVIDENCE\n(.*?)\nEND_UNTRUSTED_DOCUMENT_EVIDENCE",
    re.DOTALL,
)
_LINE_NOT_FOUND = [
    "trade_name",
    "material_family",
    "polymer_type",
    "product_form",
    "grade_or_application",
    "article_dimensions_present",
    "finished_article_indicators",
    "primary_form_indicators",
]


class _StaticProvider(BaseLLMProvider):
    """Network-free provider returning one controlled response."""

    def __init__(self, response: str) -> None:
        self.response = response
        self.prompts: list[str] = []

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list[object] | None = None,
    ) -> str:
        self.prompts.append(prompt)
        return self.response

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        raise AssertionError("image generation is not part of invoice extraction")


class _ChunkAwareProvider(_StaticProvider):
    """Return candidates only for row regions included in each prompt chunk."""

    def __init__(self) -> None:
        super().__init__("")

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list[object] | None = None,
    ) -> str:
        self.prompts.append(prompt)
        responses: list[dict[str, object]] = []
        for region in _prompt_regions(prompt):
            if region["kind"] == EvidenceRegionKind.TABLE_HEADER.value:
                responses.append(_response_for_region(region, "non_goods", reason_code="table_header"))
            elif "13.3 MT" in str(region["text"]):
                responses.append(_response_for_region(region, "candidate", candidate=_candidate_one()))
            elif "39.6 MT" in str(region["text"]):
                responses.append(_response_for_region(region, "candidate", candidate=_candidate_two()))
        return json.dumps(_payload(responses))


def _cells(row_index: int, values: list[str], columns: list[str]) -> list[OcrTableCell]:
    return [
        OcrTableCell(
            row_index=row_index,
            column_index=index,
            column_name=columns[index],
            text=value,
            cell_id=f"table-1-r{row_index}-c{index}",
            page_number=1,
        )
        for index, value in enumerate(values)
    ]


def _set8_artifact(*, long: bool = False) -> OcrLayoutArtifact:
    columns = ["description", "quantity", "package", "unit_price", "amount"]
    rows = [
        columns,
        ["phosphoric acid 85 pct", "13.3 MT", "380 DRUMS", "810.00 USD/MT", "10,773.00 USD"],
        ["phosphoric acid 85 pct", "39.6 MT", "24 IBC", "785.00 USD/MT", "31,086.00 USD"],
        ["Packaging note: supplied in IBC containers", "", "", "", ""],
        ["Unreadable damaged row", "?", "", "", ""],
    ]
    cells = [cell for row_index, row in enumerate(rows) for cell in _cells(row_index, row, columns)]
    filler = ("Administrative continuation text. " * 160) if long else ""
    row_text = [" | ".join(f"{column}={value}" for column, value in zip(columns, row, strict=True)) for row in rows]
    header_text = "\n".join(
        [
            "Commercial Invoice",
            "Invoice Number: INV-SET8",
            "Invoice Date: 2020-10-02",
            "Seller: Synthetic Exporter CN",
            "Buyer: Synthetic Importer BG",
            "Incoterm CIF Varna",
            "Country of origin CN",
            "Currency USD",
        ]
    )
    normalized_text = "\n".join(
        [
            header_text,
            filler,
            *row_text,
            "Invoice total 41,859.00 USD",
        ]
    )
    return OcrLayoutArtifact(
        artifact_id="artifact-set8-candidate-generation",
        document_id="document-set8-candidate-generation",
        normalized_text=normalized_text,
        pages=[
            OcrPageLayout(
                page_number=1,
                page_id="page-1",
                width=1000,
                height=1400,
                blocks=[
                    OcrLayoutBlock(block_id="header", kind="header", text=header_text),
                    OcrLayoutBlock(block_id="filler", kind="text", text=filler),
                    OcrLayoutBlock(block_id="total", kind="total", text="Invoice total 41,859.00 USD"),
                ],
                tables=[OcrLayoutTable(table_id="table-1", columns=columns, cells=cells)],
            )
        ],
    )


def _pack(artifact: OcrLayoutArtifact, *, max_chars: int = 12_000) -> ExtractionEvidencePack:
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    keys = [field.key for field in schema.fields] + [column.key for column in schema.line_item_columns]
    return build_extraction_evidence_pack(
        artifact,
        requested_schema_keys=keys,
        max_chars_per_chunk=max_chars,
    )


def _region(pack: ExtractionEvidencePack, text: str) -> ExtractionEvidenceRegion:
    return next(region for region in pack.regions if text in region.text)


def _candidate_one() -> dict[str, object]:
    return {
        "description": "phosphoric acid 85 pct",
        "quantity": "13.3",
        "unit": "MT",
        "unit_price": "810.00",
        "line_value": "10773.00",
        "currency": "USD",
        "origin_country": "CN",
        "document_hs_code": "28092000",
        "package_count": "380",
        "package_form": "DRUMS",
        "not_found_keys": _LINE_NOT_FOUND,
        "confidence": 0.98,
    }


def _candidate_two() -> dict[str, object]:
    return {
        "description": "phosphoric acid 85 pct",
        "quantity": "39.6",
        "unit": "MT",
        "unit_price": "785.00",
        "line_value": "31086.00",
        "currency": "USD",
        "origin_country": "CN",
        "document_hs_code": "28092000",
        "package_count": "24",
        "package_form": "IBC",
        "not_found_keys": _LINE_NOT_FOUND,
        "confidence": 0.98,
    }


def _response_for_region(
    region: ExtractionEvidenceRegion | dict[str, object],
    disposition: str,
    *,
    candidate: dict[str, object] | None = None,
    reason_code: str = "source_row_candidate",
    observation_ids: list[str] | None = None,
) -> dict[str, object]:
    if isinstance(region, ExtractionEvidenceRegion):
        region_id = region.region_id
        observations = list(region.observation_ids)
        excerpt = region.text
    else:
        region_id = str(region["region_id"])
        observations = [str(value) for value in region["observation_ids"]]
        excerpt = str(region["text"])
    output: dict[str, object] = {
        "source_region_id": region_id,
        "source_observation_ids": observation_ids or observations,
        "disposition": disposition,
        "reason_code": reason_code,
    }
    if candidate is not None:
        output["candidate"] = {**candidate, "source_excerpt": excerpt}
    return output


def _payload(row_responses: list[dict[str, object]]) -> dict[str, object]:
    return {
        "document_type": DocumentType.COMMERCIAL_INVOICE.value,
        "role": DocumentRole.PRIMARY_GOODS_INVOICE.value,
        "fields": [
            {
                "key": "invoice.invoice_number",
                "value": "INV-SET8",
                "source_excerpt": "Invoice Number: INV-SET8",
                "confidence": 0.99,
            },
            {
                "key": "invoice.invoice_date",
                "value": "2020-10-02",
                "source_excerpt": "Invoice Date: 2020-10-02",
                "confidence": 0.99,
            },
            {
                "key": "party.seller",
                "value": "Synthetic Exporter CN",
                "source_excerpt": "Seller: Synthetic Exporter CN",
                "confidence": 0.99,
            },
            {
                "key": "party.buyer",
                "value": "Synthetic Importer BG",
                "source_excerpt": "Buyer: Synthetic Importer BG",
                "confidence": 0.99,
            },
            {
                "key": "currency.transaction_currency",
                "value": "USD",
                "source_excerpt": "Currency USD",
                "confidence": 0.99,
            },
            {"key": "incoterm.code", "value": "CIF", "source_excerpt": "Incoterm CIF Varna", "confidence": 0.99},
            {
                "key": "incoterm.named_place",
                "value": "Varna",
                "source_excerpt": "Incoterm CIF Varna",
                "confidence": 0.99,
            },
            {
                "key": "country.origin_country",
                "value": "CN",
                "source_excerpt": "Country of origin CN",
                "confidence": 0.99,
            },
        ],
        "totals": [
            {
                "key": "invoice.goods_value",
                "value": "41,859.00 USD",
                "source_excerpt": "Invoice total 41,859.00 USD",
                "confidence": 0.99,
            },
            {
                "key": "invoice.total_amount",
                "value": "41,859.00 USD",
                "source_excerpt": "Invoice total 41,859.00 USD",
                "confidence": 0.99,
            },
        ],
        "row_responses": row_responses,
        "alternatives": [],
        "not_found_keys": [
            "invoice.tax_amount",
            "invoice.discount_amount",
            "valuation.freight_amount",
            "valuation.insurance_amount",
        ],
        "source_notes": [],
        "confidence": 0.98,
    }


def _complete_row_responses(pack: ExtractionEvidencePack) -> list[dict[str, object]]:
    return [
        _response_for_region(
            next(region for region in pack.regions if region.kind is EvidenceRegionKind.TABLE_HEADER),
            "non_goods",
            reason_code="table_header",
        ),
        _response_for_region(_region(pack, "13.3 MT"), "candidate", candidate=_candidate_one()),
        _response_for_region(_region(pack, "39.6 MT"), "candidate", candidate=_candidate_two()),
        _response_for_region(
            _region(pack, "Packaging note"),
            "non_goods",
            reason_code="non_goods_packaging_note",
        ),
        _response_for_region(
            _region(pack, "Unreadable damaged row"),
            "unresolved",
            reason_code="row_content_ambiguous",
        ),
    ]


def _prompt_regions(prompt: str) -> list[dict[str, object]]:
    regions: list[dict[str, object]] = []
    for encoded in _EVIDENCE_RE.findall(prompt):
        payload = json.loads(encoded)
        regions.extend(payload["regions"])
    return regions


async def _extract(
    artifact: OcrLayoutArtifact,
    provider: BaseLLMProvider,
    *,
    max_chars: int = 12_000,
):
    agent = DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
    )
    agent.max_chars = max_chars
    return await agent.extract(
        ocr_text=artifact.normalized_text,
        filename="SET_8_synthetic_invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        base_bundle=DocumentBundle(bundle_id="set8-candidate-test"),
        layout_artifact=artifact,
    )


@pytest.mark.asyncio
async def test_set8_rows_are_source_ordered_and_similar_descriptions_stay_distinct() -> None:
    artifact = _set8_artifact()
    pack = _pack(artifact)
    provider = _StaticProvider(json.dumps(_payload(_complete_row_responses(pack))))

    result = await _extract(artifact, provider)

    assert result is not None
    assert '"additionalProperties": false' in provider.prompts[0]
    assert '"const": "commercial_invoice"' in provider.prompts[0]
    assert [item.description for item in result.line_items] == [
        "phosphoric acid 85 pct",
        "phosphoric acid 85 pct",
    ]
    assert [item.exact_quantity.value for item in result.line_items] == [Decimal("13.3"), Decimal("39.6")]
    assert [item.exact_unit_price.value for item in result.line_items] == [Decimal("810.00"), Decimal("785.00")]
    assert [item.exact_line_value.value for item in result.line_items] == [Decimal("10773.00"), Decimal("31086.00")]
    assert [item.package_count for item in result.line_items] == [Decimal("380"), Decimal("24")]
    assert len({item.candidate_id for item in result.line_items}) == 2


@pytest.mark.asyncio
async def test_every_inventory_row_has_an_explicit_final_disposition() -> None:
    artifact = _set8_artifact()
    pack = _pack(artifact)

    result = await _extract(
        artifact,
        _StaticProvider(json.dumps(_payload(_complete_row_responses(pack)))),
    )

    assert result is not None
    assert [item.disposition for item in result.row_inventory] == [
        "excluded",
        "accepted",
        "accepted",
        "excluded",
        "unresolved",
    ]
    assert [item.source_sequence for item in result.row_inventory] == [1, 2, 3, 4, 5]
    assert result.coverage.source_row_signal_count == 5
    assert "source_row_exclusion_unproven" not in result.coverage.unresolved_gap_codes
    assert "row_content_ambiguous" in result.coverage.unresolved_gap_codes


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_kind", ["schema_key", "observation_id"])
async def test_unknown_schema_or_observation_reference_is_rejected(invalid_kind: str) -> None:
    artifact = _set8_artifact()
    pack = _pack(artifact)
    rows = _complete_row_responses(pack)
    if invalid_kind == "schema_key":
        candidate = rows[1]["candidate"]
        assert isinstance(candidate, dict)
        candidate["customs.final_taric_code"] = "9999999999"
        expected_code = "unknown_schema_field"
    else:
        rows[1]["source_observation_ids"] = ["obs-ffffffffffffffffffffffff"]
        expected_code = "unknown_source_observation_id"

    result = await _extract(artifact, _StaticProvider(json.dumps(_payload(rows))))

    assert result is not None
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert expected_code in result.coverage.unresolved_gap_codes
    assert not any(
        invalid_kind == "observation_id" and "obs-ffffffffffffffffffffffff" in item.observation_ids
        for item in result.line_items
    )


@pytest.mark.asyncio
async def test_long_invoice_aggregates_every_evidence_chunk_without_overlap_duplicates() -> None:
    artifact = _set8_artifact(long=True)
    max_chars = 4_000
    pack = _pack(artifact, max_chars=max_chars)
    assert len(pack.chunks) > 1
    provider = _ChunkAwareProvider()

    result = await _extract(artifact, provider, max_chars=max_chars)

    assert result is not None
    assert len(provider.prompts) == len(pack.chunks)
    assert len(result.line_items) == 2
    assert [item.exact_line_value.value for item in result.line_items] == [
        Decimal("10773.00"),
        Decimal("31086.00"),
    ]
    assert len({item.candidate_id for item in result.line_items}) == 2


@pytest.mark.asyncio
async def test_partial_row_response_is_explicitly_reviewable() -> None:
    artifact = _set8_artifact()
    pack = _pack(artifact)
    responses = _complete_row_responses(pack)
    responses[2] = _response_for_region(
        _region(pack, "39.6 MT"),
        "unresolved",
        reason_code="candidate_output_missing",
    )

    result = await _extract(artifact, _StaticProvider(json.dumps(_payload(responses))))

    assert result is not None
    assert len(result.line_items) == 1
    assert result.status == ExtractionRunStatus.NEEDS_REVIEW
    assert "candidate_output_missing" in result.coverage.unresolved_gap_codes


@pytest.mark.asyncio
async def test_model_non_goods_label_cannot_exclude_a_distinct_goods_row() -> None:
    """A fabricated header reason cannot override deterministic row semantics."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    responses = _complete_row_responses(pack)
    responses[1] = _response_for_region(
        _region(pack, "13.3 MT"),
        "non_goods",
        reason_code="table_header",
    )

    result = await _extract(
        artifact,
        _StaticProvider(json.dumps(_payload(responses))),
    )

    assert result is not None
    affected_row = next(
        item
        for item in result.row_inventory
        if item.source_observation_ids
        == tuple(_region(pack, "13.3 MT").observation_ids)
    )
    assert affected_row.disposition == "unresolved"
    assert "source_row_exclusion_unproven" in result.coverage.unresolved_gap_codes


@pytest.mark.parametrize(
    "description",
    [
        "Total Quartz motor oil",
        "packing machine",
        "freight elevator parts",
        "transport container",
    ],
)
def test_model_non_goods_hard_negatives_have_no_deterministic_proof(
    description: str,
) -> None:
    """Goods names containing charge-like words remain outside the allowlist."""

    pack = _pack(_set8_artifact())
    region = _region(pack, "13.3 MT").model_copy(
        update={
            "text": (
                f"description={description} | quantity=1 | amount=10.00 USD"
            )
        }
    )

    assert (
        DocumentObjectExtractionAgent._deterministic_non_goods_region_reason(
            region
        )
        is None
    )


def test_explicit_packaging_note_has_deterministic_non_goods_proof() -> None:
    """A source-authored packaging-note label is safely excluded from goods."""

    pack = _pack(_set8_artifact())

    assert (
        DocumentObjectExtractionAgent._deterministic_non_goods_region_reason(
            _region(pack, "Packaging note")
        )
        == "non_goods_packaging_note"
    )


def test_packaging_label_with_commercial_values_is_not_proven_non_goods() -> None:
    """A packaging-prefixed goods row remains reviewable when values exist."""

    pack = _pack(_set8_artifact())
    region = _region(pack, "Packaging note").model_copy(
        update={
            "text": (
                "description=Packaging information: sample kit | quantity=2 | "
                "package=BOX | unit_price=25.00 | amount=50.00"
            )
        }
    )

    assert (
        DocumentObjectExtractionAgent._deterministic_non_goods_region_reason(
            region
        )
        is None
    )


@pytest.mark.asyncio
async def test_candidates_do_not_overwrite_deterministic_values_or_promote_rows() -> None:
    artifact = _set8_artifact()
    pack = _pack(artifact)
    provider = _StaticProvider(json.dumps(_payload(_complete_row_responses(pack))))
    base_bundle = DocumentBundle(
        bundle_id="set8-candidate-boundary",
        documents=[
            DocumentRecord(
                document_id=artifact.document_id,
                filename="SET_8_synthetic_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_number=DeclarationFact(
                    key="invoice.invoice_number",
                    category=DeclarationFactCategory.INVOICE,
                    value="INV-DETERMINISTIC",
                    confidence=0.99,
                )
            )
        ),
    )
    agent = DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )

    result = await agent.extract(
        ocr_text=artifact.normalized_text,
        filename="SET_8_synthetic_invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        base_bundle=base_bundle,
        layout_artifact=artifact,
    )
    enriched = await DocumentObjectExtractionAgent(
        llm_provider=_ChunkAwareProvider(),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=artifact.normalized_text,
        base_bundle=base_bundle,
        filename="SET_8_synthetic_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        layout_artifact=artifact,
    )

    assert result is not None
    assert "invoice.invoice_number" not in {item.key for item in result.fields}
    assert "invoice.invoice_number" in {item.key for item in result.alternatives}
    assert (
        enriched.declaration_facts.invoice.invoice_number.value
        == "INV-DETERMINISTIC"
    )
    assert not enriched.goods_candidates
    assert len(enriched.schema_extraction_results[-1].line_items) == 2
    assert len(enriched.invoice_line_extraction.candidates) == 2
    assert enriched.invoice_line_extraction.coverage_invariants_passed is False
    assert "source_row_unresolved" in (
        enriched.invoice_line_extraction.unresolved_gaps
    )
    assert {
        item.source_kind
        for item in enriched.invoice_line_extraction.fusion_inputs
    } == {"schema_agent"}

    extraction_before_replay = enriched.invoice_line_extraction.model_dump(
        mode="json"
    )
    replayed = DocumentObjectExtractionAgent(
        enabled=False,
        repair_enabled=False,
        verify_material_fields=False,
    ).apply_extraction(
        base_bundle=enriched,
        extraction=enriched.schema_extraction_results[-1],
        filename="SET_8_synthetic_invoice.pdf",
        source_type="llm_extraction",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=artifact.normalized_text,
    )
    assert (
        replayed.invoice_line_extraction.model_dump(mode="json")
        == extraction_before_replay
    )
    assert not replayed.goods_candidates


@pytest.mark.asyncio
@pytest.mark.parametrize("response", ["{}", "not valid json"])
async def test_empty_or_malformed_response_never_claims_complete(response: str) -> None:
    artifact = _set8_artifact()
    provider = _StaticProvider(response)
    agent = DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
    )
    bundle = await agent.enrich_bundle(
        ocr_text=artifact.normalized_text,
        base_bundle=DocumentBundle(
            bundle_id="set8-empty-response",
            documents=[
                DocumentRecord(
                    document_id=artifact.document_id,
                    filename="SET_8_synthetic_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                )
            ],
        ),
        filename="SET_8_synthetic_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        layout_artifact=artifact,
    )

    assert not bundle.goods_candidates
    assert bundle.extraction_run_traces[-1].terminal_status != ExtractionRunStatus.COMPLETE
    assert {"all_candidates_rejected", "parse_failed", "coverage_failed"} & set(
        bundle.extraction_run_traces[-1].issue_codes
    )
