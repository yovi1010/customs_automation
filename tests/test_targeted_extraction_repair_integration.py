"""Post-fusion integration tests for evidence-scoped extraction repair."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from decimal import Decimal
from typing import Literal

import pytest

from customs_assistant.batch.document_intelligence.extraction_coverage import (
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionStage,
    InvoiceLineExtractionState,
)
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

_UNTRUSTED_EVIDENCE_RE = re.compile(
    r"BEGIN_UNTRUSTED_DOCUMENT_EVIDENCE\n(.*?)\n"
    r"END_UNTRUSTED_DOCUMENT_EVIDENCE",
    re.DOTALL,
)
_REPAIR_EVIDENCE_RE = re.compile(
    r"Affected evidence regions:\n(.*?)\n\nAllowed repair candidate fields:",
    re.DOTALL,
)
_IMMUTABLE_CANDIDATES_RE = re.compile(
    r"Immutable correct candidates \(identity and digest only\):\n(.*?)\n\n"
    r"Affected evidence regions:",
    re.DOTALL,
)
_HEADER_NOT_FOUND = [
    "incoterm.code",
    "incoterm.named_place",
    "country.origin_country",
    "invoice.tax_amount",
    "invoice.discount_amount",
    "valuation.freight_amount",
    "valuation.insurance_amount",
]
_ROW_NOT_FOUND = [
    "document_hs_code",
    "trade_name",
    "material_family",
    "polymer_type",
    "product_form",
    "grade_or_application",
    "package_form",
    "article_dimensions_present",
    "finished_article_indicators",
    "primary_form_indicators",
    "origin_country",
]


RepairMode = Literal[
    "add",
    "malformed",
    "mutate_immutable",
    "unknown_observation",
    "provider_failure",
]


class _DynamicRepairProvider(BaseLLMProvider):
    """Network-free provider driven by stable IDs in each runtime prompt."""

    model = "gpt-6-luna"

    async def generate_structured(self, prompt: str, *, response_model, system=None, **kwargs):
        """Validate the candidate generation contract before repair is exercised."""
        from types import SimpleNamespace
        raw = await self.generate(prompt, system=system, json_mode=True)
        return SimpleNamespace(parsed=response_model.model_validate_json(raw))

    def __init__(
        self,
        *,
        complete_generation: bool = False,
        repair_mode: RepairMode = "add",
    ) -> None:
        self.complete_generation = complete_generation
        self.repair_mode = repair_mode
        self.generation_calls = 0
        self.repair_calls = 0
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
        """Return exhaustive candidates first and one targeted operation second."""

        del system, temperature, max_tokens, tools
        assert json_mode is True
        self.prompts.append(prompt)
        await asyncio.sleep(0.005)
        if "Targeted extraction repair schema version" in prompt:
            self.repair_calls += 1
            if self.repair_mode == "provider_failure":
                raise TimeoutError("synthetic targeted repair timeout")
            if self.repair_mode == "malformed":
                return "{not-json"
            return self._repair_response(prompt)

        self.generation_calls += 1
        return self._generation_response(prompt)

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Reject image calls in the layout-text extraction workflow."""

        raise AssertionError("unexpected image call")

    def _generation_response(self, prompt: str) -> str:
        regions = _candidate_prompt_regions(prompt)
        def cited_field(key: str, value: str, excerpt: str) -> dict[str, object]:
            field = _field(key, value, excerpt)
            source = next(region for region in regions if excerpt in str(region["text"]))
            field["observation_ids"] = source["observation_ids"]
            return field

        row_responses: list[dict[str, object]] = []
        for region in regions:
            kind = str(region["kind"])
            text = str(region["text"])
            if kind == "table_header":
                row_responses.append(_row_response(region, disposition="non_goods", reason="table_header"))
            elif "Widget Alpha" in text:
                row_responses.append(
                    _row_response(
                        region,
                        disposition="candidate",
                        reason="source_row_candidate",
                        candidate=_row_candidate(
                            description="Widget Alpha",
                            quantity="2",
                            unit_price="10.00",
                            line_value="20.00",
                            source_excerpt=text,
                        ),
                    )
                )
            elif "Widget Beta" in text:
                if self.complete_generation:
                    row_responses.append(
                        _row_response(
                            region,
                            disposition="candidate",
                            reason="source_row_candidate",
                            candidate=_row_candidate(
                                description="Widget Beta",
                                quantity="3",
                                unit_price="10.00",
                                line_value="30.00",
                                source_excerpt=text,
                            ),
                        )
                    )
                else:
                    row_responses.append(
                        _row_response(
                            region,
                            disposition="unresolved",
                            reason="candidate_output_missing",
                        )
                    )

        return json.dumps(
            {
                "schema_version": "primary-invoice-candidates.v1",
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "fields": [
                    cited_field("invoice.invoice_number", "INV-REPAIR-1", "Invoice Number: INV-REPAIR-1"),
                    cited_field("invoice.invoice_date", "2026-07-16", "Invoice Date: 2026-07-16"),
                    cited_field("party.seller", "Synthetic Exporter", "Seller: Synthetic Exporter"),
                    cited_field("party.buyer", "Synthetic Importer", "Buyer: Synthetic Importer"),
                    cited_field("currency.transaction_currency", "EUR", "Currency: EUR"),
                ],
                "totals": [
                    cited_field("invoice.goods_value", "50.00 EUR", "Goods value: 50.00 EUR"),
                    cited_field("invoice.total_amount", "50.00 EUR", "Invoice total: 50.00 EUR"),
                ],
                "alternatives": [],
                "row_responses": row_responses,
                "not_found_keys": _HEADER_NOT_FOUND,
                "source_notes": [],
                "confidence": 0.96,
                "output_complete": True,
                "omitted_source_region_ids": [],
            }
        )

    def _repair_response(self, prompt: str) -> str:
        regions = _repair_prompt_regions(prompt)
        beta = next(region for region in regions if "Widget Beta" in str(region["text"]))
        observation_id = str(beta["source_observation_ids"][0])
        if self.repair_mode == "mutate_immutable":
            immutable_match = _IMMUTABLE_CANDIDATES_RE.search(prompt)
            if immutable_match is None:
                raise AssertionError("repair prompt did not declare immutable candidates")
            immutable = json.loads(immutable_match.group(1))
            return json.dumps(
                {
                    "schema_version": "extraction_repair_response.v1",
                    "operations": [
                        {
                            "operation_id": "repair-mutate-immutable-alpha",
                            "operation": "replace_candidate_value",
                            "target_candidate_id": immutable[0]["candidate_id"],
                            "field_key": "line_value",
                            "proposed_value": "30.00",
                            "source_observation_ids": [observation_id],
                            "reason_code": "invoice_total_unreconciled",
                        }
                    ],
                }
            )
        if self.repair_mode == "unknown_observation":
            observation_id = "obs-ffffffffffffffffffffffff"
        candidate = {
            "description": "Widget Beta",
            "quantity": "3",
            "unit": "EA",
            "unit_price": "10.00",
            "line_value": "30.00",
            "currency": "EUR",
            "source_observation_ids": [observation_id],
            "confidence": 0.97,
        }
        return json.dumps(
            {
                "schema_version": "extraction_repair_response.v1",
                "operations": [
                    {
                        "operation_id": "repair-add-widget-beta",
                        "operation": "add_candidate",
                        "proposed_candidates": [candidate],
                        "source_observation_ids": [observation_id],
                        "reason_code": "recover_missing_invoice_row",
                        "confidence": 0.97,
                    }
                ],
            }
        )


def _field(key: str, value: str, source_excerpt: str) -> dict[str, object]:
    return {
        "key": key,
        "value": value,
        "source_excerpt": source_excerpt,
        "confidence": 0.97,
    }


def _row_candidate(
    *,
    description: str,
    quantity: str,
    unit_price: str,
    line_value: str,
    source_excerpt: str,
) -> dict[str, object]:
    return {
        "description": description,
        "quantity": quantity,
        "unit": "EA",
        "unit_price": unit_price,
        "line_value": line_value,
        "currency": "EUR",
        "not_found_keys": _ROW_NOT_FOUND,
        "source_excerpt": source_excerpt,
        "confidence": 0.97,
    }


def _row_response(
    region: dict[str, object],
    *,
    disposition: str,
    reason: str,
    candidate: dict[str, object] | None = None,
) -> dict[str, object]:
    response: dict[str, object] = {
        "source_region_id": region["region_id"],
        "source_observation_ids": region["observation_ids"],
        "disposition": disposition,
        "reason_code": reason,
    }
    if candidate is not None:
        response["candidate"] = candidate
    return response


def _candidate_prompt_regions(prompt: str) -> list[dict[str, object]]:
    match = _UNTRUSTED_EVIDENCE_RE.search(prompt)
    if match is None:
        raise AssertionError("candidate prompt did not contain an evidence pack")
    payload = json.loads(match.group(1))
    return list(payload["regions"])


def _repair_prompt_regions(prompt: str) -> list[dict[str, object]]:
    match = _REPAIR_EVIDENCE_RE.search(prompt)
    if match is None:
        raise AssertionError("repair prompt did not contain affected evidence")
    return list(json.loads(match.group(1)))


def _artifact() -> OcrLayoutArtifact:
    columns = [
        "description",
        "quantity",
        "unit",
        "unit_price",
        "line_value",
        "currency",
    ]
    rows = [
        columns,
        ["Widget Alpha", "2", "EA", "10.00", "20.00", "EUR"],
        ["Widget Beta", "3", "EA", "10.00", "30.00", "EUR"],
    ]
    cells = [
        OcrTableCell(
            row_index=row_index,
            column_index=column_index,
            column_name=columns[column_index],
            text=value,
            cell_id=f"invoice-table-r{row_index}-c{column_index}",
            page_number=1,
        )
        for row_index, row in enumerate(rows)
        for column_index, value in enumerate(row)
    ]
    header = "\n".join(
        [
            "Commercial Invoice",
            "Invoice Number: INV-REPAIR-1",
            "Invoice Date: 2026-07-16",
            "Seller: Synthetic Exporter",
            "Buyer: Synthetic Importer",
            "Currency: EUR",
        ]
    )
    total = "Goods value: 50.00 EUR\nInvoice total: 50.00 EUR"
    normalized_rows = [
        " | ".join(f"{column}={value}" for column, value in zip(columns, row, strict=True)) for row in rows
    ]
    return OcrLayoutArtifact(
        artifact_id="artifact-targeted-repair-integration",
        document_id="document-targeted-repair-integration",
        normalized_text="\n".join([header, *normalized_rows, total]),
        pages=[
            OcrPageLayout(
                page_number=1,
                page_id="page-targeted-repair-1",
                width=1_000,
                height=1_400,
                blocks=[
                    OcrLayoutBlock(block_id="invoice-header", kind="header", text=header),
                    OcrLayoutBlock(block_id="invoice-total", kind="total", text=total),
                ],
                tables=[
                    OcrLayoutTable(
                        table_id="invoice-table",
                        columns=columns,
                        cells=cells,
                    )
                ],
            )
        ],
    )


def _base_bundle() -> DocumentBundle:
    return DocumentBundle(
        bundle_id="packet-targeted-repair-integration",
        documents=[
            DocumentRecord(
                document_id="document-targeted-repair-integration",
                segment_id="segment-targeted-repair-integration",
                filename="synthetic-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
                source_artifact_ids=["artifact-targeted-repair-integration"],
            )
        ],
    )


async def _enrich(
    provider: _DynamicRepairProvider,
    *,
    repair_enabled: bool = True,
) -> DocumentBundle:
    artifact = _artifact()
    return await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=repair_enabled,
        repair_max_attempts=1 if repair_enabled else 0,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=artifact.normalized_text,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        layout_artifact=artifact,
    )


@pytest.mark.asyncio
async def test_layout_repair_adds_missing_row_and_remains_reviewable() -> None:
    """One cited operation is projected, replayed, and never auto-approved."""

    provider = _DynamicRepairProvider()
    bundle = await _enrich(provider)

    assert provider.generation_calls == 1
    assert provider.repair_calls == 1
    repair_prompt = next(prompt for prompt in provider.prompts if "Targeted extraction repair schema version" in prompt)
    repair_regions = _repair_prompt_regions(repair_prompt)
    goods_regions = [region for region in repair_regions if region["kind"] == "table_row"]
    assert len(goods_regions) == 1
    assert "Widget Beta" in str(goods_regions[0]["text"])
    assert {region["kind"] for region in repair_regions} == {"table_row", "table_header", "total"}
    assert "Widget Alpha" not in repair_prompt
    assert "source_row_unresolved" in repair_prompt
    assert "invoice_total_unreconciled" not in repair_prompt
    trace = bundle.extraction_run_traces[-1]
    generation_events = [event for event in trace.events if event.stage is ExtractionStage.GENERATION]
    repair_events = [event for event in trace.events if event.stage is ExtractionStage.REPAIR]
    assert len(generation_events) == 1
    assert len(repair_events) == 1
    assert trace.events.index(generation_events[0]) < trace.events.index(repair_events[0])
    assert trace.repair_attempt_count == 1
    repair_event = repair_events[0]
    assert repair_event.candidate_counts["repair_attempts"] == 1
    assert repair_event.candidate_counts["accepted_repair_operations"] == 1
    assert repair_event.candidate_counts["rejected_repair_operations"] == 0
    assert repair_event.candidate_counts["repair_input_tokens"] > 0
    assert repair_event.candidate_counts["repair_output_tokens"] > 0
    assert repair_event.duration_ms > 0

    extraction = bundle.invoice_line_extraction
    assert len(extraction.repair_attempts) == 1
    diagnostic = extraction.repair_attempts[0]
    assert diagnostic.status == "projected"
    assert diagnostic.improved is True
    expected_operation_id = "repair-op-" + hashlib.sha256(b"repair-add-widget-beta").hexdigest()[:24]
    assert diagnostic.accepted_operation_ids == (expected_operation_id,)
    assert "repair-add-widget-beta" not in diagnostic.model_dump_json()
    assert diagnostic.provider_call_count == 1
    assert diagnostic.duration_ms > 0
    assert diagnostic.input_token_estimate > 0
    assert diagnostic.output_token_estimate > 0
    assert diagnostic.estimated_cost_usd > Decimal("0")
    assert diagnostic.before_input_sha256
    assert diagnostic.after_input_sha256
    assert diagnostic.before_input_sha256 != diagnostic.after_input_sha256

    assert [candidate.description for candidate in extraction.candidates] == [
        "Widget Alpha",
        "Widget Beta",
    ]
    assert extraction.candidates[0].candidate_id in repair_prompt
    assert len({candidate.candidate_id for candidate in extraction.candidates}) == 2
    assert all(candidate.observation_ids for candidate in extraction.candidates)
    assert all(
        candidate.provenance
        and candidate.provenance[0].table_id == "invoice-table"
        and candidate.provenance[0].row_number is not None
        for candidate in extraction.candidates
    )

    assert extraction.coverage_evaluation_input is not None
    assert extraction.coverage.evaluator_version
    assert extraction.coverage.input_sha256 == (extraction.coverage_evaluation_input.content_sha256)
    replayed = evaluate_invoice_line_coverage(extraction.coverage_evaluation_input)
    normalized_replay_coverage = replayed.coverage.model_copy(
        update={
            "legacy_shadow": extraction.coverage.legacy_shadow,
            "issues": extraction.coverage.issues,
            "field_decisions": extraction.coverage.field_decisions,
        },
        deep=True,
    )
    assert normalized_replay_coverage == extraction.coverage
    assert list(replayed.candidates) == extraction.candidates
    assert list(replayed.row_inventory) == extraction.row_inventory
    assert list(replayed.requested_keys) == extraction.requested_keys
    assert list(replayed.not_found_keys) == extraction.not_found_keys
    assert list(replayed.unresolved_keys) == extraction.unresolved_keys
    assert replayed.coverage_invariants_passed is (extraction.coverage_invariants_passed)
    assert "source_row_unresolved" not in diagnostic.after_issue_codes

    assert extraction.status is ExtractionRunStatus.NEEDS_REVIEW
    assert extraction.state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert extraction.coverage_invariants_passed is False
    assert trace.terminal_status is ExtractionRunStatus.NEEDS_REVIEW


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("repair_enabled", "complete_generation"),
    [(False, False), (True, True)],
)
async def test_disabled_or_ineligible_extraction_does_not_call_repair(
    repair_enabled: bool,
    complete_generation: bool,
) -> None:
    """The repair provider is not called when policy or failed scope is absent."""

    provider = _DynamicRepairProvider(complete_generation=complete_generation)
    bundle = await _enrich(provider, repair_enabled=repair_enabled)

    assert provider.generation_calls == 1
    assert provider.repair_calls == 0
    assert bundle.invoice_line_extraction.repair_attempts == []
    assert all(event.stage is not ExtractionStage.REPAIR for event in bundle.extraction_run_traces[-1].events)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsupported_issue_scope",
    [
        (("candidate_source_anchor_missing", True),),
        (("invoice_total_source_precision_unverified", False),),
        (("source_row_exclusion_unproven", False),),
        (
            ("invoice_total_source_precision_unverified", False),
            ("invoice_total_missing_for_reconciliation", False),
        ),
        (("currency_reconciliation_failed", False),),
    ],
)
async def test_unsupported_only_failure_does_not_consume_repair_call(
    monkeypatch: pytest.MonkeyPatch,
    unsupported_issue_scope: tuple[tuple[str, bool], ...],
) -> None:
    """Failures outside the operation schema remain reviewable without an LLM call."""

    original_apply = DocumentObjectExtractionAgent._apply_extraction_with_metrics

    def _inject_unsupported_only_failure(
        agent: DocumentObjectExtractionAgent,
        *args: object,
        **kwargs: object,
    ) -> tuple[DocumentBundle, int]:
        result_bundle, accepted_rows = original_apply(agent, *args, **kwargs)
        baseline = result_bundle.invoice_line_extraction
        cited_issue = next(issue for issue in baseline.coverage.issues if issue.source_observation_ids)
        candidate_id = baseline.candidates[0].candidate_id
        unsupported_issues = tuple(
            cited_issue.model_copy(
                update={
                    "issue_id": f"unsupported-repair-scope-{index}",
                    "code": issue_code,
                    "severity": "blocked",
                    "affected_candidate_ids": (candidate_id,) if candidate_scoped else (),
                    "field_keys": (
                        (f"line_items[{candidate_id}].source_anchor",)
                        if candidate_scoped
                        else ("invoice.total_amount",)
                    ),
                },
                deep=True,
            )
            for index, (issue_code, candidate_scoped) in enumerate(
                unsupported_issue_scope,
                start=1,
            )
        )
        unsupported_issue_codes = tuple(issue.code for issue in unsupported_issues)
        coverage = baseline.coverage.model_copy(
            update={
                "issues": unsupported_issues,
                "unresolved_gap_codes": unsupported_issue_codes,
            },
            deep=True,
        )
        result_bundle.invoice_line_extraction = baseline.model_copy(
            update={
                "coverage": coverage,
                "unresolved_gaps": list(unsupported_issue_codes),
            },
            deep=True,
        )
        return result_bundle, accepted_rows

    monkeypatch.setattr(
        DocumentObjectExtractionAgent,
        "_apply_extraction_with_metrics",
        _inject_unsupported_only_failure,
    )
    provider = _DynamicRepairProvider()

    bundle = await _enrich(provider)

    assert provider.generation_calls == 1
    assert provider.repair_calls == 0
    assert bundle.invoice_line_extraction.repair_attempts == []
    assert all(event.stage is not ExtractionStage.REPAIR for event in bundle.extraction_run_traces[-1].events)


@pytest.mark.asyncio
async def test_oversized_repair_scope_is_not_sent_to_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A packet-wide prompt is bounded and remains reviewable without a call."""

    monkeypatch.setattr(
        DocumentObjectExtractionAgent,
        "_targeted_repair_prompt",
        lambda _self, **_kwargs: "x" * 50_000,
    )
    provider = _DynamicRepairProvider()

    bundle = await _enrich(provider)

    assert provider.generation_calls == 1
    assert provider.repair_calls == 0
    assert bundle.invoice_line_extraction.repair_attempts == []
    trace = bundle.extraction_run_traces[-1]
    event = next(item for item in trace.events if item.stage is ExtractionStage.REPAIR)
    assert event.reason_codes == ["repair_scope_too_large"]
    assert event.candidate_counts["repair_attempts"] == 0
    assert trace.repair_attempt_count == 0


@pytest.mark.asyncio
async def test_unexpected_projection_error_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A projector defect cannot abort the document-enrichment request."""

    def _raise_projection_error(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("synthetic projection failure")

    monkeypatch.setattr(
        "customs_assistant.batch.document_intelligence.structured_extraction.apply_targeted_extraction_repair",
        _raise_projection_error,
    )
    provider = _DynamicRepairProvider()

    bundle = await _enrich(provider)

    assert provider.repair_calls == 1
    diagnostic = bundle.invoice_line_extraction.repair_attempts[0]
    assert diagnostic.status == "rejected"
    assert diagnostic.rejections[0].reason_code == "repair_projection_failed"
    trace = bundle.extraction_run_traces[-1]
    event = next(item for item in trace.events if item.stage is ExtractionStage.REPAIR)
    assert event.error_class == "RuntimeError"
    assert trace.terminal_status is ExtractionRunStatus.NEEDS_REVIEW


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("repair_mode", "expected_status", "expected_reason"),
    [
        ("unknown_observation", "rejected", "unknown_source_observation_id"),
        ("mutate_immutable", "rejected", "repair_out_of_scope"),
        ("malformed", "parse_failed", None),
        ("provider_failure", "provider_failed", None),
    ],
)
async def test_failed_repair_preserves_the_post_fusion_baseline(
    repair_mode: RepairMode,
    expected_status: str,
    expected_reason: str | None,
) -> None:
    """Rejected or failed operations retain the original candidate projection."""

    provider = _DynamicRepairProvider(repair_mode=repair_mode)
    bundle = await _enrich(provider)

    assert provider.generation_calls == 1
    assert provider.repair_calls == 1
    extraction = bundle.invoice_line_extraction
    assert [candidate.description for candidate in extraction.candidates] == ["Widget Alpha"]
    assert extraction.status is ExtractionRunStatus.BLOCKED
    assert extraction.coverage_invariants_passed is False
    assert len(extraction.repair_attempts) == 1
    diagnostic = extraction.repair_attempts[0]
    assert diagnostic.status == expected_status
    assert diagnostic.improved is False
    if expected_reason is not None:
        assert expected_reason in {rejection.reason_code for rejection in diagnostic.rejections}
    trace = bundle.extraction_run_traces[-1]
    repair_event = next(event for event in trace.events if event.stage is ExtractionStage.REPAIR)
    assert repair_event.status is ExtractionRunStatus.NEEDS_REVIEW
    assert trace.terminal_status is ExtractionRunStatus.NEEDS_REVIEW
