"""Acceptance tests for exhaustive, inventory-bound primary-invoice generation."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from types import SimpleNamespace

import pytest

from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    ExtractionEvidencePack,
    ExtractionEvidenceRegion,
    build_extraction_evidence_pack,
)
from customs_assistant.batch.document_intelligence.extraction_candidates import CandidateFieldValue
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    FieldValueOrigin,
    GoodsLineCandidate,
    InvoiceDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.review_draft_projection import (
    build_reviewed_ocr_draft_projection,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.ocr_artifacts import (
    OcrReviewDraft,
    artifact_content_hash,
    canonicalize_layout_artifact,
)
from customs_assistant.batch.ocr_quality import (
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrLayoutTable,
    OcrPageLayout,
    OcrTableCell,
)
from customs_assistant.core.llm_providers import BaseLLMProvider
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import ExactCustomsNumber
from app.routes.batch_review_surface import _candidate_review_facts, _reviewed_goods_row_from_candidate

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

    model = "gpt-6-luna"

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

    async def generate_structured(
        self,
        prompt: str,
        *,
        response_model,
        system: str | None = None,
        images: list[str] | None = None,
        max_tokens: int = 4096,
        reasoning_effort: str = "medium",
    ):
        """Return a locally validated strict response without a provider call."""

        self.prompts.append(prompt)
        return SimpleNamespace(parsed=response_model.model_validate_json(self.response))


class _ChunkAwareProvider(_StaticProvider):
    """Return candidates only for row regions included in each prompt chunk."""

    def __init__(self) -> None:
        super().__init__("")

    async def generate_structured(
        self,
        prompt: str,
        *,
        response_model,
        system: str | None = None,
        images: list[str] | None = None,
        max_tokens: int = 4096,
        reasoning_effort: str = "medium",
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
        payload = _payload(responses)
        # This test isolates row coverage across chunks; the static header
        # candidates belong to the canonical SET_8 artifact, not each chunk.
        payload["fields"] = []
        payload["totals"] = []
        return SimpleNamespace(parsed=response_model.model_validate(payload))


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


def _payload(
    row_responses: list[dict[str, object]],
    *,
    evidence_pack: ExtractionEvidencePack | None = None,
) -> dict[str, object]:
    payload = {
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
    pack = evidence_pack or _pack(_set8_artifact())
    for field in [*payload["fields"], *payload["totals"]]:
        excerpt = " ".join(str(field["source_excerpt"]).split()).casefold()
        region = next(
            (
                item for item in pack.regions
                if excerpt and excerpt in " ".join(item.text.split()).casefold()
            ),
            None,
        )
        if region is not None:
            field["observation_ids"] = list(region.observation_ids)
    return payload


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
    assert [item.exact_unit_price.raw_token for item in result.line_items] == ["810.00", "785.00"]
    assert [item.exact_line_value.value for item in result.line_items] == [Decimal("10773.00"), Decimal("31086.00")]
    assert [item.package_count for item in result.line_items] == [Decimal("380"), Decimal("24")]
    assert len({item.candidate_id for item in result.line_items}) == 2


@pytest.mark.asyncio
async def test_exact_candidate_values_reach_confirmed_review_projection() -> None:
    """Printed numeric tokens survive candidate conversion and review DTO serialization."""

    artifact = canonicalize_layout_artifact(
        _set8_artifact(),
        source_content=b"synthetic SET_8 invoice",
        run_id="synthetic-review-projection",
    )
    pack = _pack(artifact)
    extraction = await _extract(
        artifact,
        _StaticProvider(json.dumps(_payload(_complete_row_responses(pack), evidence_pack=pack))),
    )
    assert extraction is not None
    bundle = DocumentObjectExtractionAgent(enabled=False).apply_extraction(
        base_bundle=DocumentBundle(bundle_id="set8-review-projection"),
        extraction=extraction,
        filename="SET_8_synthetic_invoice.pdf",
        source_type="synthetic_luna_candidates",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=artifact.normalized_text,
    )
    candidates = bundle.invoice_line_extraction.candidates
    draft_rows = tuple(
        ReviewedGoodsRow(
            line_id=f"field_goods_candidate_{index}",
            description=candidate.description,
            quantity=candidate.exact_quantity,
            unit=candidate.unit,
            unit_price=candidate.exact_unit_price,
            unit_price_unit=candidate.unit_price_unit,
            line_value=candidate.exact_value,
            currency=candidate.currency or None,
            observation_ids=tuple(candidate.observation_ids),
        )
        for index, candidate in enumerate(candidates, 1)
    )
    draft = OcrReviewDraft(
        draft_id="set8-reviewed-draft",
        document_id=artifact.document_id,
        base_artifact_id=artifact.artifact_id,
        base_artifact_sha256=artifact_content_hash(artifact),
        revision=1,
        reviewed_rows=draft_rows,
        confirmed_field_keys=("field_goods_candidates_reviewed",),
    )

    projection, reviewed_rows = build_reviewed_ocr_draft_projection(
        draft=draft,
        artifact=artifact,
        candidates=candidates,
    )

    assert [row.unit_price.raw_token for row in reviewed_rows] == ["810.00", "785.00"]
    assert [row.line_value.raw_token for row in reviewed_rows] == ["10773.00", "31086.00"]
    serialized = projection.model_dump(mode="json")
    assert serialized["schema_version"] == "reviewed_ocr_draft_projection.v1"
    reviewed_payloads = [row.model_dump(mode="json") for row in reviewed_rows]
    assert reviewed_payloads[0]["unit_price"]["raw_token"] == "810.00"
    assert reviewed_payloads[1]["line_value"]["raw_token"] == "31086.00"


def _set6_adjustment_artifact() -> OcrLayoutArtifact:
    """Build one goods row followed by a credit and final total."""

    columns = ["description", "quantity", "unit_price", "amount"]
    rows = [
        columns,
        ["Synthetic polymer granules", "2 MT", "50.00 USD/MT", "100.00 USD"],
        ["Credit note", "", "", "10.00 USD"],
        ["Invoice total", "", "", "90.00 USD"],
    ]
    cells = [cell for row_index, row in enumerate(rows) for cell in _cells(row_index, row, columns)]
    row_text = [
        " | ".join(f"{column}={value}" for column, value in zip(columns, row, strict=True))
        for row in rows
    ]
    normalized_text = (
        "Commercial Invoice\nInvoice Number: INV-SET6\nCurrency USD\n"
        + "\n".join(row_text)
    )
    return OcrLayoutArtifact(
        artifact_id="artifact-set6-adjustment-regression",
        document_id="document-set6-adjustment-regression",
        normalized_text=normalized_text,
        pages=[
            OcrPageLayout(
                page_number=1,
                page_id="page-1",
                width=1000,
                height=1400,
                blocks=[OcrLayoutBlock(block_id="header", kind="header", text=normalized_text)],
                tables=[OcrLayoutTable(table_id="table-1", columns=columns, cells=cells)],
            )
        ],
    )


@pytest.mark.asyncio
async def test_set6_goods_row_survives_separate_credit_and_final_total() -> None:
    """A one-line SET_6 shape keeps adjustments out of the goods candidates."""

    artifact = canonicalize_layout_artifact(
        _set6_adjustment_artifact(),
        source_content=b"synthetic SET_6 adjustment invoice",
        run_id="synthetic-set6-reviewed-draft",
    )
    pack = _pack(artifact)
    header = next(region for region in pack.regions if region.kind is EvidenceRegionKind.TABLE_HEADER)
    goods = next(
        region for region in pack.regions
        if region.kind is EvidenceRegionKind.TABLE_ROW and "Synthetic polymer granules" in region.text
    )
    credit = next(
        region for region in pack.regions
        if region.kind is EvidenceRegionKind.TABLE_ROW and "Credit note" in region.text
    )
    total = next(
        region for region in pack.regions
        if region.kind is EvidenceRegionKind.TABLE_ROW and "Invoice total" in region.text
    )
    rows = [
        _response_for_region(header, "non_goods", reason_code="table_header"),
        _response_for_region(
            goods,
            "candidate",
            candidate={
                "description": "Synthetic polymer granules",
                "quantity": "2",
                "unit": "MT",
                "unit_price": "50.00",
                "unit_price_unit": "MT",
                "line_value": "100.00",
                "currency": "USD",
                "source_excerpt": goods.text,
            },
        ),
        _response_for_region(credit, "non_goods", reason_code="credit_row"),
        _response_for_region(total, "non_goods", reason_code="total_row"),
    ]
    payload = _payload(rows, evidence_pack=pack)
    for item in payload["totals"]:
        item["value"] = "90.00 USD" if item["key"] == "invoice.total_amount" else "100.00 USD"
        item["source_excerpt"] = total.text

    extraction = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert extraction is not None
    assert [item.description for item in extraction.line_items] == [
        "Synthetic polymer granules"
    ], (extraction.coverage.unresolved_gap_codes, extraction.row_inventory)
    assert [item.disposition for item in extraction.row_inventory] == [
        "excluded",
        "accepted",
        "excluded",
        "excluded",
    ]
    bundle = DocumentObjectExtractionAgent(enabled=False).apply_extraction(
        base_bundle=DocumentBundle(bundle_id="set6-adjustment"),
        extraction=extraction,
        filename="SET_6_synthetic_invoice.pdf",
        source_type="synthetic_luna_candidates",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=artifact.normalized_text,
    )
    assert len(bundle.invoice_line_extraction.candidates) == 1
    candidate = bundle.invoice_line_extraction.candidates[0]
    assert candidate.description == "Synthetic polymer granules"
    reviewed = ReviewedGoodsRow(
        line_id="field_goods_candidate_1",
        description=candidate.description,
        quantity=candidate.exact_quantity,
        unit=candidate.unit,
        unit_price=candidate.exact_unit_price,
        unit_price_unit=candidate.unit_price_unit,
        line_value=candidate.exact_value,
        currency=candidate.currency or None,
        observation_ids=tuple(candidate.observation_ids),
    )
    draft = OcrReviewDraft(
        draft_id="set6-reviewed-draft",
        document_id=artifact.document_id,
        base_artifact_id=artifact.artifact_id,
        base_artifact_sha256=artifact_content_hash(artifact),
        revision=1,
        reviewed_rows=(reviewed,),
        confirmed_field_keys=("field_goods_candidates_reviewed",),
    )
    projection, reviewed_rows = build_reviewed_ocr_draft_projection(
        draft=draft,
        artifact=artifact,
        candidates=bundle.invoice_line_extraction.candidates,
    )
    assert len(reviewed_rows) == 1
    assert reviewed_rows[0].line_value.raw_token == "100.00"
    assert len(projection.included_source_candidate_ids) == 1
    assert "Credit note" not in reviewed_rows[0].description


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
        expected_code = "candidate_provider_failed"
    else:
        rows[1]["source_observation_ids"] = ["obs-ffffffffffffffffffffffff"]
        expected_code = "candidate_provider_failed"

    result = await _extract(artifact, _StaticProvider(json.dumps(_payload(rows))))

    assert result is not None
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert expected_code in result.coverage.unresolved_gap_codes
    assert not any(
        invalid_kind == "observation_id" and "obs-ffffffffffffffffffffffff" in item.observation_ids
        for item in result.line_items
    )


@pytest.mark.asyncio
async def test_known_source_excerpt_with_wrong_field_role_is_rejected() -> None:
    """A valid source ID does not prove that its text supports the field role."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    payload = _payload(_complete_row_responses(pack))
    payload["fields"][0]["source_excerpt"] = "Currency USD"

    result = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert result is not None
    assert "candidate_field_role_unsupported" in result.coverage.unresolved_gap_codes
    assert not any(
        fact.key == "invoice.invoice_number"
        for fact in result.fields
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("excerpt_mode", ["fabricated", "misrowed"])
async def test_candidate_row_excerpt_must_be_supported_by_its_cited_source_region(
    excerpt_mode: str,
) -> None:
    """A valid row citation cannot be paired with invented or neighboring text."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    rows = _complete_row_responses(pack)
    injected_excerpt = (
        "phosphoric acid | line total 999,999 USD"
        if excerpt_mode == "fabricated"
        else rows[2]["candidate"]["source_excerpt"]
    )
    rows[1]["candidate"]["source_excerpt"] = injected_excerpt

    result = await _extract(artifact, _StaticProvider(json.dumps(_payload(rows))))

    assert result is not None
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert not any(
        row.exact_quantity and row.exact_quantity.value == Decimal("13.3")
        and row.source_provenance[0].excerpt == injected_excerpt
        for row in result.line_items
    )
    assert any(row.source_sequence == 2 and row.disposition == "unresolved" for row in result.row_inventory)


@pytest.mark.asyncio
async def test_candidate_field_value_must_be_grounded_in_cited_excerpt() -> None:
    """A valid invoice-number citation cannot support a fabricated number."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    payload = _payload(_complete_row_responses(pack), evidence_pack=pack)
    payload["fields"][0]["value"] = "FAKE-999"

    result = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert result is not None
    assert not any(field.key == "invoice.invoice_number" for field in result.fields)
    assert "invoice.invoice_number" in result.unresolved_keys
    assert "candidate_field_value_unsupported" in result.coverage.unresolved_gap_codes


@pytest.mark.parametrize(
    ("field_key", "value", "source_excerpt"),
    [
        ("invoice.invoice_number", "Invoice", "Invoice Number: INV-123"),
        ("party.seller", "Seller", "Seller: ACME GmbH"),
        ("incoterm.code", "Incoterm", "Incoterm: CIF Varna"),
    ],
)
def test_field_label_token_cannot_be_selected_as_its_value(
    field_key: str,
    value: str,
    source_excerpt: str,
) -> None:
    """A source label identifies the field but does not ground its value."""

    candidate = CandidateFieldValue(
        key=field_key,
        value=value,
        source_excerpt=source_excerpt,
        observation_ids=("obs-0123456789abcdef01234567",),
    )

    assert DocumentObjectExtractionAgent._candidate_field_role_supported(
        field_key, source_excerpt
    )
    assert not DocumentObjectExtractionAgent._candidate_field_value_supported(candidate)


@pytest.mark.asyncio
async def test_source_backed_number_and_date_normalization_remain_supported() -> None:
    """Explicit source tokens allow decimal regrouping and unambiguous date normalization."""

    artifact = _set8_artifact()
    page = artifact.pages[0]
    header = page.blocks[0]
    updated_header = header.text.replace("2020-10-02", "02.10.2020")
    artifact = artifact.model_copy(update={
        "normalized_text": artifact.normalized_text.replace("2020-10-02", "02.10.2020"),
        "pages": [page.model_copy(update={"blocks": [header.model_copy(update={"text": updated_header}), *page.blocks[1:]]})],
    })
    pack = _pack(artifact)
    payload = _payload(_complete_row_responses(pack), evidence_pack=pack)
    payload["fields"][1].update(
        value="2020-10-02",
        source_excerpt="Invoice Date: 02.10.2020",
    )
    header_region = next(region for region in pack.regions if region.kind is EvidenceRegionKind.HEADER)
    payload["fields"][1]["observation_ids"] = list(header_region.observation_ids)
    payload["totals"][1]["value"] = "41859.00 USD"

    result = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert result is not None
    assert any(
        field.key == "invoice.invoice_date" and field.value == "2020-10-02"
        for field in result.fields
    )
    assert any(
        field.key == "invoice.total_amount" and field.value == "41859.00 USD"
        for field in result.totals
    )


@pytest.mark.asyncio
async def test_candidate_row_amount_must_be_grounded_in_its_labeled_source_cell() -> None:
    """A printed row citation cannot ground a line value absent from its amount cell."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    rows = _complete_row_responses(pack)
    rows[1]["candidate"]["line_value"] = "999999"

    result = await _extract(artifact, _StaticProvider(json.dumps(_payload(rows))))

    assert result is not None
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert not any(
        item.exact_line_value and item.exact_line_value.value == Decimal("999999")
        for item in result.line_items
    )
    first_goods_row = next(row for row in result.row_inventory if row.source_sequence == 2)
    assert first_goods_row.disposition == "unresolved"
    assert "candidate_row_value_unsupported" in first_goods_row.reason_codes


@pytest.mark.asyncio
async def test_candidate_unit_basis_conflict_with_printed_header_stays_unresolved() -> None:
    """The printed table basis wins; an unsupported candidate denominator is reviewable."""

    artifact = _set8_artifact()
    page = artifact.pages[0]
    table = page.tables[0]
    table = table.model_copy(update={
        "columns": ["description", "quantity", "package", "Unit Price (MT)", "amount"],
        "cells": [
            cell.model_copy(update={"column_name": "Unit Price (MT)"})
            if cell.column_name == "unit_price" else cell
            for cell in table.cells
        ],
    })
    artifact = artifact.model_copy(update={"pages": [page.model_copy(update={"tables": [table]})]})
    pack = _pack(artifact)
    responses = _complete_row_responses(pack)
    responses[1]["candidate"]["unit_price_unit"] = "KG"

    result = await _extract(artifact, _StaticProvider(json.dumps(_payload(responses, evidence_pack=pack))))

    assert result is not None
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert "candidate_price_basis_conflict" in result.coverage.unresolved_gap_codes
    row = next(row for row in result.row_inventory if row.source_sequence == 2)
    assert row.disposition == "unresolved"
    candidate = next(item for item in result.line_items if item.description == "phosphoric acid 85 pct")
    assert candidate.unit_price_unit == "mt"
    basis = next(item for item in candidate.source_provenance if item.field_path == "line_items.unit_price_unit")
    assert "Unit Price (MT)" in basis.excerpt


@pytest.mark.asyncio
async def test_same_document_buyer_and_unrelated_date_cannot_support_seller_or_invoice_date() -> None:
    """Source membership does not let another party/date role support a field."""

    artifact = _set8_artifact()
    page = artifact.pages[0]
    header = page.blocks[0]
    header = header.model_copy(update={"text": header.text + "\nShipment arrival date: 2020-10-02"})
    artifact = artifact.model_copy(update={
        "normalized_text": artifact.normalized_text + "\nShipment arrival date: 2020-10-02",
        "pages": [page.model_copy(update={"blocks": [header, *page.blocks[1:] ]})],
    })
    pack = _pack(artifact)
    payload = _payload(_complete_row_responses(pack), evidence_pack=pack)
    payload["fields"][1]["source_excerpt"] = "Shipment arrival date: 2020-10-02"
    payload["fields"][2]["source_excerpt"] = "Buyer: Synthetic Importer BG"
    header_region = next(region for region in pack.regions if region.kind is EvidenceRegionKind.HEADER)
    payload["fields"][1]["observation_ids"] = list(header_region.observation_ids)
    payload["fields"][2]["observation_ids"] = list(header_region.observation_ids)

    result = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert result is not None
    assert not any(field.key in {"party.seller", "invoice.invoice_date"} for field in result.fields)
    assert "party.seller" in result.unresolved_keys
    assert "invoice.invoice_date" in result.unresolved_keys


@pytest.mark.asyncio
async def test_default_gpt5_mini_layout_path_uses_compatible_generation() -> None:
    """The default provider remains usable when strict Luna output is unavailable."""

    class DefaultProvider(_StaticProvider):
        model = "gpt-5-mini"

        def __init__(self, response):
            super().__init__(response)
            self.generate_calls = 0

        async def generate_structured(self, *args, **kwargs):
            raise AssertionError("default provider must not enter Luna-only strict mode")

        async def generate(self, *args, **kwargs):
            self.generate_calls += 1
            self.prompts.append(args[0] if args else kwargs["prompt"])
            return self.response

    artifact = _set8_artifact()
    provider = DefaultProvider("{}")

    result = await _extract(artifact, provider)

    assert result is not None
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert provider.generate_calls == 1
    assert provider.prompts


@pytest.mark.asyncio
async def test_field_without_explicit_observation_citation_is_not_selected() -> None:
    """Matching text cannot be used to invent the model's omitted citation."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    payload = _payload(_complete_row_responses(pack), evidence_pack=pack)
    payload["fields"][0].pop("observation_ids")

    result = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert result is not None
    assert result.status in {ExtractionRunStatus.NEEDS_REVIEW, ExtractionRunStatus.BLOCKED}
    assert not any(field.key == "invoice.invoice_number" for field in result.fields)


def test_candidate_value_origins_survive_reviewed_draft_export_serialization() -> None:
    """Calculated unit price and normalized value origin reach reviewer DTOs."""

    artifact = canonicalize_layout_artifact(
        _set8_artifact(),
        source_content=b"synthetic reviewer origin lineage",
        run_id="synthetic-review-origin-lineage",
    )
    source_region = _region(_pack(artifact), "13.3 MT")
    candidate = GoodsLineCandidate(
        candidate_id="field_goods_candidate_1",
        description="phosphoric acid 85 pct",
        quantity=13.3,
        exact_quantity=ExactCustomsNumber.parse("13.3", locale="en"),
        unit="MT",
        unit_price=810.0,
        exact_unit_price=ExactCustomsNumber.parse("810.00", locale="en", currency="USD"),
        exact_value=ExactCustomsNumber.parse("10773.00", locale="en", currency="USD"),
        value=10773.0,
        currency="USD",
        unit_price_origin=FieldValueOrigin.CALCULATED,
        line_value_origin=FieldValueOrigin.INFERRED,
        provenance=[
            EvidenceProvenance(
                source_document_id=artifact.document_id,
                field_path="goods.line_items",
                excerpt=source_region.text,
                observation_ids=list(source_region.observation_ids),
            )
        ],
        observation_ids=list(source_region.observation_ids),
    )

    reviewed_row = _reviewed_goods_row_from_candidate(candidate)
    reviewed_fact = next(
        fact for fact in _candidate_review_facts(candidate, ())
        if fact.field_key == "line_value"
    )
    draft = OcrReviewDraft(
        draft_id="candidate-origin-lineage-draft",
        document_id=artifact.document_id,
        base_artifact_id=artifact.artifact_id,
        base_artifact_sha256=artifact_content_hash(artifact),
        revision=1,
        reviewed_rows=(reviewed_row,),
        confirmed_field_keys=("field_goods_candidates_reviewed",),
    )

    projection, projected_rows = build_reviewed_ocr_draft_projection(
        draft=draft,
        artifact=artifact,
        candidates=(candidate,),
    )

    serialized = draft.model_dump(mode="json")

    assert reviewed_row.unit_price_origin is FieldValueOrigin.CALCULATED
    assert reviewed_row.line_value_origin is FieldValueOrigin.INFERRED
    assert reviewed_fact.value_origin == "inferred"
    assert serialized["reviewed_rows"][0]["unit_price"]["raw_token"] == "810.00"
    assert serialized["reviewed_rows"][0]["unit_price_origin"] == "calculated"
    assert serialized["reviewed_rows"][0]["line_value_origin"] == "inferred"
    assert len(projected_rows) == 1
    assert projected_rows[0].unit_price_origin is FieldValueOrigin.CALCULATED
    assert projected_rows[0].line_value_origin is FieldValueOrigin.INFERRED
    assert projected_rows[0].observation_ids == tuple(source_region.observation_ids)
    assert projected_rows[0].unit_price.raw_token == "810.00"
    assert projected_rows[0].line_value.raw_token == "10773.00"
    assert projection.included_source_candidate_ids == (candidate.candidate_id,)


@pytest.mark.asyncio
async def test_candidate_origin_and_incoterm_roles_cannot_be_swapped_within_same_document() -> None:
    """Source membership cannot make origin evidence support an Incoterm, or vice versa."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    payload = _payload(_complete_row_responses(pack), evidence_pack=pack)
    payload["fields"][5]["source_excerpt"] = "Country of origin CN"
    payload["fields"][7]["source_excerpt"] = "Incoterm CIF Varna"
    header_region = next(region for region in pack.regions if region.kind is EvidenceRegionKind.HEADER)
    payload["fields"][5]["observation_ids"] = list(header_region.observation_ids)
    payload["fields"][7]["observation_ids"] = list(header_region.observation_ids)

    result = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert result is not None
    assert not any(field.key in {"country.origin_country", "incoterm.code"} for field in result.fields)
    assert "country.origin_country" in result.unresolved_keys
    assert "incoterm.code" in result.unresolved_keys
    assert not DocumentObjectExtractionAgent._candidate_field_role_supported(
        "transport.carrier", "Shipper: Synthetic Exporter"
    )


@pytest.mark.asyncio
async def test_incoterm_code_without_place_does_not_support_named_place() -> None:
    """A printed Incoterm code remains usable while its absent place stays unresolved."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    payload = _payload(_complete_row_responses(pack), evidence_pack=pack)
    payload["fields"][5].update(value="CIF", source_excerpt="Incoterm CIF")
    payload["fields"][6].update(value="CIF", source_excerpt="Incoterm CIF")
    header_region = next(
        region for region in pack.regions if region.kind is EvidenceRegionKind.HEADER
    )
    payload["fields"][5]["observation_ids"] = list(header_region.observation_ids)
    payload["fields"][6]["observation_ids"] = list(header_region.observation_ids)

    result = await _extract(artifact, _StaticProvider(json.dumps(payload)))

    assert result is not None
    assert any(field.key == "incoterm.code" and field.value == "CIF" for field in result.fields)
    assert not any(field.key == "incoterm.named_place" for field in result.fields)
    assert "incoterm.named_place" in result.unresolved_keys
    assert not DocumentObjectExtractionAgent._candidate_field_role_supported(
        "incoterm.named_place", "Incoterms: CIF"
    )
    assert DocumentObjectExtractionAgent._candidate_field_role_supported(
        "incoterm.named_place", "Incoterms: CIF Varna"
    )


@pytest.mark.parametrize(
    ("field_key", "source_excerpt"),
    [
        ("party.seller", "Exporter: Synthetic Exporter"),
        ("party.exporter", "Seller: Synthetic Exporter"),
        ("party.buyer", "Consignee: Synthetic Importer"),
        ("party.consignee", "Buyer: Synthetic Importer"),
        ("invoice.goods_value", "Invoice Total: 41,859.00 USD"),
        ("invoice.total_amount", "Goods Subtotal: 41,859.00 USD"),
    ],
)
def test_canonical_field_roles_do_not_overlap_on_party_and_amount_labels(
    field_key: str,
    source_excerpt: str,
) -> None:
    """Exporter, consignee, goods subtotal, and invoice total have distinct roles."""

    assert not DocumentObjectExtractionAgent._candidate_field_role_supported(
        field_key, source_excerpt
    )


@pytest.mark.parametrize(
    ("field_key", "source_excerpt"),
    [
        ("party.seller", "Seller: Synthetic Trading Ltd"),
        ("party.exporter", "Exporter: Synthetic Export Ltd"),
        ("party.buyer", "Buyer: Synthetic Import Ltd"),
        ("party.consignee", "Consignee: Synthetic Receiver Ltd"),
        ("invoice.goods_value", "Goods Subtotal: 41,859.00 USD"),
        ("invoice.total_amount", "Invoice Total: 41,859.00 USD"),
    ],
)
def test_canonical_party_and_amount_labels_support_their_own_fields(
    field_key: str,
    source_excerpt: str,
) -> None:
    """Distinct labels still support their matching canonical field."""

    assert DocumentObjectExtractionAgent._candidate_field_role_supported(
        field_key, source_excerpt
    )


@pytest.mark.asyncio
async def test_supported_row_with_uncertain_non_goods_role_stays_reviewable() -> None:
    """Regex uncertainty keeps a model-supported row in the review layer."""

    artifact = _set8_artifact()
    pack = _pack(artifact)
    rows = _complete_row_responses(pack)
    rows[-1] = _response_for_region(
        _region(pack, "Unreadable damaged row"),
        "non_goods",
        candidate={
            "description": "Unreadable damaged row",
            "source_excerpt": "Synthetic coated sample | amount=12.00",
        },
        reason_code="model_non_goods_uncertain",
    )

    result = await _extract(artifact, _StaticProvider(json.dumps(_payload(rows))))

    assert result is not None
    uncertain = next(row for row in result.row_inventory if row.source_sequence == 5)
    assert uncertain.disposition == "unresolved"
    assert uncertain.candidate_ids
    assert any(item.description == "Unreadable damaged row" for item in result.line_items)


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


def test_wire_schema_binds_field_keys_rows_and_printed_numeric_tokens():
    from customs_assistant.batch.document_intelligence.extraction_candidates import candidate_response_model
    from pydantic import ValidationError
    pack = _pack(_set8_artifact())
    wire = candidate_response_model(pack, pack.chunks[0], {"invoice.total_amount"})
    payload = _payload(_complete_row_responses(pack))
    payload["fields"] = []
    payload["totals"] = []
    payload["alternatives"] = []
    payload["not_found_keys"] = []
    payload["chunk_id"] = pack.chunks[0].chunk_id
    wire.model_validate(payload)
    payload["row_responses"][1]["candidate"]["quantity"] = 13.3
    with pytest.raises(ValidationError):
        wire.model_validate(payload)
