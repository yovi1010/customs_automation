"""Trust-boundary regressions for exhaustive primary-invoice candidates."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    build_extraction_evidence_pack,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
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


def _table(*, page_number: int = 1) -> OcrLayoutTable:
    columns = ["description", "quantity", "unit_price", "amount"]
    values = [
        columns,
        ["PHOSPHORIC ACID 85% LOT A", "13.3 MT", "810.00 USD/MT", "10773.00 USD"],
        ["PHOSPHORIC ACID 85% LOT B", "39.6 MT", "785.00 USD/MT", "31086.00 USD"],
    ]
    cells = [
        OcrTableCell(
            row_index=row_index,
            column_index=column_index,
            column_name=columns[column_index],
            text=text,
            cell_id=f"table-1-r{row_index}-c{column_index}",
            page_number=page_number,
        )
        for row_index, row in enumerate(values)
        for column_index, text in enumerate(row)
    ]
    return OcrLayoutTable(table_id="table-1", columns=columns, cells=cells)


def _artifact(
    *,
    page_number: int = 1,
    conflicting_headers: bool = False,
) -> OcrLayoutArtifact:
    first_header = "Commercial Invoice\nInvoice Number: INV-A\nCurrency USD"
    row_text = (
        "PHOSPHORIC ACID 85% LOT A | 13.3 MT | 810.00 USD/MT | 10773.00 USD\n"
        "PHOSPHORIC ACID 85% LOT B | 39.6 MT | 785.00 USD/MT | 31086.00 USD"
    )
    if not conflicting_headers:
        return OcrLayoutArtifact(
            artifact_id="artifact-primary-candidate-boundary",
            document_id="layout-document-primary-candidate-boundary",
            normalized_text=f"{first_header}\n{row_text}\nInvoice total 41859.00 USD",
            pages=[
                OcrPageLayout(
                    page_number=page_number,
                    page_id=f"page-{page_number}",
                    width=1000,
                    height=1400,
                    blocks=[
                        OcrLayoutBlock(block_id="header-a", kind="header", text=first_header),
                        OcrLayoutBlock(
                            block_id="total",
                            kind="total",
                            text="Invoice total 41859.00 USD",
                        ),
                    ],
                    tables=[_table(page_number=page_number)],
                )
            ],
        )

    filler = "Administrative continuation evidence. " * 420
    second_header = "Commercial Invoice\nInvoice Number: INV-B\nCurrency USD"
    return OcrLayoutArtifact(
        artifact_id="artifact-primary-candidate-conflict",
        document_id="layout-document-primary-candidate-conflict",
        normalized_text=(
            f"{first_header}\n{filler}\n{second_header}\n{row_text}\n"
            "Invoice total 41859.00 USD"
        ),
        pages=[
            OcrPageLayout(
                page_number=1,
                page_id="page-1",
                width=1000,
                height=1400,
                blocks=[
                    OcrLayoutBlock(block_id="header-a", kind="header", text=first_header),
                    OcrLayoutBlock(block_id="continuation", kind="text", text=filler),
                ],
            ),
            OcrPageLayout(
                page_number=2,
                page_id="page-2",
                width=1000,
                height=1400,
                blocks=[
                    OcrLayoutBlock(block_id="header-b", kind="header", text=second_header),
                    OcrLayoutBlock(
                        block_id="total",
                        kind="total",
                        text="Invoice total 41859.00 USD",
                    ),
                ],
                tables=[_table(page_number=2)],
            ),
        ],
    )


def _prompt_payload(prompt: str) -> dict[str, object]:
    matches = _EVIDENCE_RE.findall(prompt)
    assert len(matches) == 1
    payload = json.loads(matches[0])
    assert isinstance(payload, dict)
    return payload


def _candidate(region: dict[str, object]) -> dict[str, object]:
    text = str(region["text"])
    if "LOT A" in text:
        quantity, unit_price, line_value = "13.3", "810.00", "10773.00"
        description = "PHOSPHORIC ACID 85% LOT A"
    else:
        quantity, unit_price, line_value = "39.6", "785.00", "31086.00"
        description = "PHOSPHORIC ACID 85% LOT B"
    return {
        "description": description,
        "quantity": quantity,
        "unit": "MT",
        "unit_price": unit_price,
        "line_value": line_value,
        "currency": "USD",
        "source_excerpt": text[:500],
        "confidence": 0.98,
    }


def _row_response(
    region: dict[str, object],
    *,
    disposition: str | None = None,
    duplicate_of: str | None = None,
) -> dict[str, object]:
    kind = str(region["kind"])
    is_header = kind == EvidenceRegionKind.TABLE_HEADER.value
    response: dict[str, object] = {
        "source_region_id": region["region_id"],
        "source_observation_ids": region["observation_ids"],
        "disposition": disposition or ("non_goods" if is_header else "candidate"),
        "reason_code": "table_header" if is_header else "source_row_candidate",
    }
    if not is_header:
        response["candidate"] = _candidate(region)
    if duplicate_of is not None:
        response["duplicate_of_source_region_id"] = duplicate_of
        response["reason_code"] = "model_declared_duplicate"
    return response


class _PromptProvider(BaseLLMProvider):
    """Return a complete response for each bounded prompt chunk."""

    model = "gpt-6-luna"

    async def generate_structured(self, prompt: str, *, response_model, system=None, **kwargs):
        """Exercise the strict candidate wire contract with a synthetic response."""
        raw = await self.generate(prompt, system=system, json_mode=True)
        return SimpleNamespace(parsed=response_model.model_validate_json(raw))

    def __init__(self, *, uncited_field: bool = False, duplicate_second: bool = False) -> None:
        self.uncited_field = uncited_field
        self.duplicate_second = duplicate_second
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
        evidence = _prompt_payload(prompt)
        regions = [
            region
            for region in evidence["regions"]
            if region["kind"]
            in {EvidenceRegionKind.TABLE_HEADER.value, EvidenceRegionKind.TABLE_ROW.value}
        ]
        row_responses = [_row_response(region) for region in regions]
        if self.duplicate_second:
            goods = [
                (index, region)
                for index, region in enumerate(regions)
                if region["kind"] == EvidenceRegionKind.TABLE_ROW.value
            ]
            if len(goods) == 2:
                second_index, second_region = goods[1]
                row_responses[second_index] = _row_response(
                    second_region,
                    disposition="duplicate",
                    duplicate_of=str(goods[0][1]["region_id"]),
                )
        fields: list[dict[str, object]] = []
        if self.uncited_field:
            fields.append(
                {
                    "key": "invoice.invoice_number",
                    "value": "INV-FABRICATED",
                    "source_excerpt": "Invoice Number: INV-FABRICATED",
                    "confidence": 0.99,
                }
            )
        return json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "fields": fields,
                "totals": [],
                "alternatives": [],
                "row_responses": row_responses,
                "not_found_keys": [],
                "source_notes": [],
                "confidence": 0.98,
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
        raise AssertionError("image generation is not part of invoice extraction")


class _ConflictingHeaderProvider(_PromptProvider):
    """Return independently cited conflicting invoice numbers across chunks."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list[object] | None = None,
    ) -> str:
        raw = await super().generate(
            prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            tools=tools,
        )
        response = json.loads(raw)
        evidence = _prompt_payload(prompt)
        for expected in ("INV-A", "INV-B"):
            region = next(
                (
                    item
                    for item in evidence["regions"]
                    if f"Invoice Number: {expected}" in str(item["text"])
                ),
                None,
            )
            if region is not None:
                response["fields"] = [
                    {
                        "key": "invoice.invoice_number",
                        "value": expected,
                        "source_excerpt": f"Invoice Number: {expected}",
                        "observation_ids": [region["observation_ids"][0]],
                        "confidence": 0.99,
                        "reason_code": "printed_invoice_number",
                    }
                ]
                break
        return json.dumps(response)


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
        verify_material_fields=False,
    )
    agent.max_chars = max_chars
    return await agent.extract(
        ocr_text=artifact.normalized_text,
        filename="synthetic_invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        base_bundle=DocumentBundle(bundle_id="primary-candidate-boundary"),
        layout_artifact=artifact,
    )


@pytest.mark.asyncio
async def test_segmented_document_identity_does_not_fail_candidate_finalization() -> None:
    artifact = _artifact(page_number=7)
    provider = _PromptProvider()
    base_bundle = DocumentBundle(
        bundle_id="segmented-primary-candidate-boundary",
        documents=[
            DocumentRecord(
                document_id="upload-document-71",
                filename="synthetic_invoice.pdf",
                parent_filename="packet.pdf",
                segment_id="packet-71-pages-7",
                page_range=[7],
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
    )
    agent = DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )

    enriched = await agent.enrich_bundle(
        ocr_text=artifact.normalized_text,
        base_bundle=base_bundle,
        filename="synthetic_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        layout_artifact=artifact,
    )

    assert enriched.extraction_run_traces[-1].terminal_status != ExtractionRunStatus.FAILED
    assert enriched.schema_extraction_results
    extraction = enriched.schema_extraction_results[-1]
    assert extraction.segment_id
    assert len(extraction.line_items) == 2
    positioned_rows = [item for item in extraction.row_inventory if item.candidate_ids]
    assert {candidate_id for item in positioned_rows for candidate_id in item.candidate_ids} == {
        item.candidate_id for item in extraction.line_items
    }
    assert len({item.source_row_id for item in positioned_rows}) == 2
    assert all(
        provenance.source_document_id == extraction.document_id
        and provenance.source_segment_id == extraction.segment_id
        for item in extraction.line_items
        for provenance in item.source_provenance
    )


@pytest.mark.asyncio
async def test_unmatched_uncited_header_field_is_rejected_as_reviewable() -> None:
    artifact = _artifact()

    result = await _extract(artifact, _PromptProvider(uncited_field=True))

    assert result is not None
    assert "INV-FABRICATED" not in {
        item.value for item in [*result.fields, *result.totals, *result.alternatives]
    }
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert "candidate_field_source_unmatched" in result.coverage.unresolved_gap_codes


@pytest.mark.asyncio
async def test_conflicting_multi_chunk_fields_preserve_every_cited_alternative() -> None:
    artifact = _artifact(conflicting_headers=True)
    max_chars = 4_000
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    pack = build_extraction_evidence_pack(
        artifact,
        requested_schema_keys=[
            *(field.key for field in schema.fields),
            *(column.key for column in schema.line_item_columns),
        ],
        max_chars_per_chunk=max_chars,
    )
    assert len(pack.chunks) > 1
    provider = _ConflictingHeaderProvider()

    result = await _extract(artifact, provider, max_chars=max_chars)

    assert result is not None
    conflicting = [
        item for item in result.alternatives if item.key == "invoice.invoice_number"
    ]
    assert {item.value for item in conflicting} == {"INV-A", "INV-B"}
    assert all(
        item.source_provenance and item.source_provenance[0].observation_ids
        for item in conflicting
    )
    assert "candidate_conflict:invoice.invoice_number" in result.source_notes


@pytest.mark.asyncio
async def test_model_declared_duplicate_without_source_proof_stays_distinct() -> None:
    artifact = _artifact()

    result = await _extract(artifact, _PromptProvider(duplicate_second=True))

    assert result is not None
    assert len(result.line_items) == 2
    assert len({item.candidate_id for item in result.line_items}) == 2
    assert "duplicate" not in {item.disposition for item in result.row_inventory}
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert "duplicate_identity_unproven" in result.coverage.unresolved_gap_codes
